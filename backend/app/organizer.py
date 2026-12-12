import asyncio
import os
import re
import shutil
import time

import httpx
from pathlib import Path

from sqlalchemy import select

from .db import get_setting, session, set_setting
from .media import SUBTITLE_EXTENSIONS, work_ids
from .models import Episode, Library, MediaFile, OrganizationPlan, Season, Work, now
from .network import client, provider_config
from .nfo import write_nfo
from .paths import checked_path, digest, file_identity, safe_move


def clean_name(value):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value)).strip(" .") or "未命名"


def target_path(db, media, work, library, templates=None):
    ids = work_ids(db, work.id)
    context = {"title": clean_name(work.title), "year": f" ({work.year})" if work.year else "",
               "id": f" [tmdbid-{ids['tmdb']}]" if ids.get("tmdb") else "",
               "season": media.season or 0, "episode": media.episode or 0, "ext": Path(media.path).suffix.lower()}
    default_folder = "{title}{year}{id}"
    if work.kind == "tv" and (media.season is None or media.episode is None):
        raise ValueError("请先确认季号与集号")
    config = templates or get_setting(db, "naming")
    folder = (config.get("folder") or default_folder).format(**context)
    filename = (config.get(work.kind) or ("{title}{year}" if work.kind == "movie" else "{title} - S{season:02d}E{episode:02d}")).format(**context)
    if work.kind == "tv" and media.episode_end and media.episode_end != media.episode:
        filename += f"-E{media.episode_end:02d}"
    base = checked_path(library.path) / clean_name(folder)
    return checked_path(base / (f"Season {media.season:02d}" if work.kind == "tv" else "") / (clean_name(filename) + context["ext"]))


def make_plan(db, file_ids: list[str], library_id=None, templates=None):
    entries, targets = [], set()
    for identity in dict.fromkeys(file_ids):
        media = db.get(MediaFile, identity)
        if not media:
            raise ValueError("文件不存在")
        work = db.get(Work, media.work_id) if media.work_id else None
        library = db.get(Library, library_id or (work.library_id if work else None) or media.library_id)
        entry = {"file_id": media.id, "source": media.path, "size": media.size, "mtime": media.mtime,
                 "title": work.title if work else Path(media.path).name, "status": "ready", "operations": [], "work_id": media.work_id,
                 "season": media.season, "episode": media.episode, "library_id": library.id if library else None}
        entry.update(kind=work.kind if work else library.kind if library else "tv", episode_end=media.episode_end)
        try:
            if not work or not work.confirmed:
                raise ValueError("请先确认作品匹配")
            if not library or library.kind != work.kind:
                raise ValueError("目标媒体库类型与作品不一致")
            source = checked_path(media.path, True)
            target = target_path(db, media, work, library, templates)
            entry["target"] = str(target)
            if str(target) in targets:
                raise ValueError("多个文件将写入同一目标")
            targets.add(str(target))
            if target.exists() and target != source:
                raise ValueError("目标文件已存在")
            if source.stat().st_size != media.size or abs(source.stat().st_mtime - media.mtime) > 0.01:
                raise ValueError("源文件已变化，请重新扫描")
            existing_parent = target.parent
            while not existing_parent.exists():
                existing_parent = existing_parent.parent
            if not os.access(existing_parent, os.W_OK) or not os.access(source, os.R_OK):
                raise ValueError("源文件不可读或目标目录不可写")
            if source.stat().st_dev != existing_parent.stat().st_dev and shutil.disk_usage(existing_parent).free < media.size + 16 * 1024 * 1024:
                raise ValueError("目标磁盘可用空间不足")
            entry["operations"].append({"source": str(source), "target": str(target), "size": media.size,
                "mtime": media.mtime, "done": source == target})
            for subtitle in source.parent.iterdir():
                if subtitle.is_file() and subtitle.suffix.lower() in SUBTITLE_EXTENSIONS and (subtitle.stem == source.stem or subtitle.name.startswith(source.stem + ".")):
                    suffix = subtitle.name[len(source.stem):]
                    destination = target.with_name(target.stem + suffix)
                    if destination.exists() and destination != subtitle:
                        raise ValueError(f"字幕目标冲突：{destination.name}")
                    entry["operations"].append({"source": str(subtitle), "target": str(destination),
                        "size": subtitle.stat().st_size, "mtime": subtitle.stat().st_mtime, "done": subtitle == destination})
            entry["metadata"] = [str(target.with_suffix(".nfo"))]
            if work.kind == "tv":
                entry["metadata"] += [str(target.parent / "season.nfo"), str(target.parent.parent / "tvshow.nfo")]
        except (ValueError, OSError, KeyError) as error:
            entry.update(status="conflict", error=str(error))
        entries.append(entry)
    plan = OrganizationPlan(entries=entries)
    db.add(plan)
    db.flush()
    return plan


async def artwork(url: str, destination: Path):
    if not url or any(destination.with_suffix(ext).exists() for ext in [".jpg", ".png", ".webp"]):
        return
    temp = destination.with_suffix(destination.suffix + ".tmp")
    if not url.startswith(("http://", "https://")):
        source = checked_path(url, True)
        destination = destination.with_suffix(source.suffix.lower())
        if source != destination:
            shutil.copy2(source, destination)
        return
    async with client() as http:
        async with http.stream("GET", url) as response:
            response.raise_for_status()
            if not response.headers.get("content-type", "").startswith("image/"):
                raise ValueError("图片源返回了非图片内容")
            mime = response.headers.get("content-type", "").split(";")[0]
            destination = destination.with_suffix({"image/png": ".png", "image/webp": ".webp"}.get(mime, ".jpg"))
            size = 0
            try:
                with temp.open("wb") as stream:
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > 20 * 1024 * 1024:
                            raise ValueError("图片超过 20 MB")
                        stream.write(chunk)
                os.replace(temp, destination)
            finally:
                temp.unlink(missing_ok=True)


def _move_operation(operation, checkpoint, report):
    source, target = checked_path(operation["source"]), checked_path(operation["target"])
    if target.exists():
        if operation.get("digest"):
            if digest(target, lambda done, total: report("校验目标文件", done, total)) != operation["digest"]:
                raise FileExistsError(f"目标已存在：{target.name}")
            if source.exists() and digest(source, lambda done, total: report("校验源文件", done, total)) != operation["digest"]:
                raise ValueError("源文件内容已变化")
        elif operation.get("identity") and file_identity(target) == operation["identity"]:
            if source.exists() and not source.samefile(target):
                raise ValueError("源文件已被替换，保留文件并停止整理")
        else:
            raise FileExistsError(f"目标已存在：{target.name}")
        if source.exists() and source != target:
            source.unlink()
        return
    identity = file_identity(checked_path(source, True))
    if operation.get("identity") and operation["identity"] != identity:
        raise ValueError("源文件已变化，请重新预览")
    operation["identity"] = identity
    checkpoint()

    def verified(value):
        operation["digest"] = value
        checkpoint()

    safe_move(source, target, operation["size"], operation["mtime"], report=report, on_verified=verified)


async def execute_plan(plan_id, report):
    with session() as db:
        plan = db.get(OrganizationPlan, plan_id)
        if not plan:
            raise ValueError("整理计划不存在")
        if plan.state == "completed":
            return {"plan_id": plan_id}
        if any(e["status"] == "conflict" for e in plan.entries):
            raise ValueError("请解决预览中的冲突后重新生成计划")
        entries = plan.entries
        plan.state = "running"
    pending_images = {}
    for index, entry in enumerate(entries):
        if entry["status"] == "completed":
            continue
        last_update = 0
        def activity(phase, completed=0, total=0):
            nonlocal last_update
            timestamp = time.monotonic()
            if entry.get("activity", {}).get("phase") == phase and timestamp - last_update < 1 and completed != total:
                return
            last_update = timestamp
            entry["activity"] = {"phase": phase, "completed_bytes": completed, "total_bytes": total, "updated_at": now()}
            _save(plan_id, entries)
            percent = f" {min(100, round(completed / total * 100))}%" if total else ""
            report(index / max(len(entries), 1), f"{phase}{percent} · {Path(entry['source']).name}")
        try:
            entry["status"] = "running"
            entry.pop("error", None)
            activity("准备整理")
            with session() as db:
                media = db.get(MediaFile, entry["file_id"])
                if (media.work_id, media.season, media.episode) != (entry["work_id"], entry["season"], entry["episode"]):
                    raise ValueError("匹配结果已变化，请重新生成整理预览")
            for operation in entry["operations"]:
                if operation["done"]:
                    continue
                await asyncio.to_thread(_move_operation, operation, lambda: _save(plan_id, entries), activity)
                operation["done"] = True
                _save(plan_id, entries)
            activity("写入元数据")
            with session() as db:
                media = db.get(MediaFile, entry["file_id"])
                work = db.get(Work, media.work_id)
                ids = work_ids(db, work.id)
                target = checked_path(entry["target"], True)
                base = target.parent.parent if work.kind == "tv" else target.parent
                fields = {"title": work.title, "originaltitle": work.original_title, "plot": work.overview, "year": work.year, "genre": work.genres}
                if work.kind == "movie":
                    original_movie = Path(entry["source"]).with_suffix(".nfo")
                    if not original_movie.exists():
                        original_movie = Path(entry["source"]).parent / "movie.nfo"
                    write_nfo(target.with_suffix(".nfo"), "movie", fields, ids, original_movie)
                else:
                    original_show = next((p / "tvshow.nfo" for p in [Path(entry["source"]).parent, Path(entry["source"]).parent.parent] if (p / "tvshow.nfo").exists()), None)
                    write_nfo(base / "tvshow.nfo", "tvshow", fields, ids, original_show)
                    season = db.scalar(select(Season).where(Season.work_id == work.id, Season.number == media.season))
                    write_nfo(target.parent / "season.nfo", "season", {"title": season.title if season else f"第 {media.season} 季", "seasonnumber": media.season},
                        season.external_ids if season else {}, Path(entry["source"]).parent / "season.nfo")
                    episodes = list(db.scalars(select(Episode).where(Episode.work_id == work.id, Episode.season == media.season,
                        Episode.number.between(media.episode, media.episode_end or media.episode)).order_by(Episode.number)))
                    episode = episodes[0] if episodes else None
                    write_nfo(target.with_suffix(".nfo"), "episodedetails", {"title": " / ".join(e.title for e in episodes if e.title) or target.stem,
                        "showtitle": work.title, "season": media.season, "episode": media.episode,
                        "episodenumberend": media.episode_end or "",
                        "aired": episode.air_date if episode else None, "plot": "\n\n---\n\n".join(e.overview for e in episodes if e.overview)},
                        episode.external_ids if episode else {}, Path(entry["source"]).with_suffix(".nfo"))
                media.path, media.library_id, media.state, media.error = str(target), entry["library_id"], "organized", ""
                media.mtime, media.size = target.stat().st_mtime, target.stat().st_size
                images = [(work.poster, base / "poster.jpg"), (work.backdrop, base / "backdrop.jpg")]
                if work.kind == "tv" and season and season.poster:
                    images.append((season.poster, target.parent / "poster.jpg"))
            for url, destination in images:
                activity("保存图片")
                if str(destination) in pending_images:
                    continue
                try:
                    await artwork(url, destination)
                except (OSError, ValueError, httpx.HTTPError) as exc:
                    if not url:
                        raise
                    pending_images[str(destination)] = {"url": url, "error": str(exc)}
                    with session() as db:
                        key = "artwork:" + plan_id
                        set_setting(db, key, {**get_setting(db, key), **pending_images})
            entry["status"] = "completed"
            entry["completed_at"] = now()
            entry.pop("error", None)
            entry.pop("activity", None)
        except Exception as error:
            entry.update(status="failed", error=str(error))
            _save(plan_id, entries, "failed", str(error))
            with session() as db:
                media = db.get(MediaFile, entry["file_id"])
                media.error = str(error)
            raise
        _save(plan_id, entries)
        report((index + 1) / max(len(entries), 1), f"已整理 {index + 1} / {len(entries)}")
    _save(plan_id, entries, "completed")
    config = provider_config()
    if config.get("jellyfin_url") and config.get("jellyfin_token"):
        try:
            async with client(internal=True) as http:
                response = await http.post(config["jellyfin_url"].rstrip("/") + "/Library/Refresh", headers={"X-Emby-Token": config["jellyfin_token"]})
                response.raise_for_status()
        except Exception:
            return {"plan_id": plan_id, "warning": "整理已完成，Jellyfin 刷新失败，可在 Jellyfin 中手动扫描"}
    return {"plan_id": plan_id}


def _save(identity, entries, state="running", error=""):
    import copy
    with session() as db:
        plan = db.get(OrganizationPlan, identity)
        plan.entries, plan.state, plan.error = copy.deepcopy(entries), state, error
