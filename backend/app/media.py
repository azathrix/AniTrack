import asyncio
import json
import re
import shutil
from datetime import date
from pathlib import Path

from guessit import guessit
from sqlalchemy import select

from .db import session
from .identities import bind_season_identity, find_identity
from .models import DownloadTask, Downloader, Episode, ExternalIdentity, Library, MediaFile, Season, Work, now
from .nfo import read_nfo
from .paths import checked_path, map_remote_path

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".webm", ".wmv", ".m2ts"}
SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx"}


def parse_name(name: str) -> dict:
    guessed = dict(guessit(name))
    result = json.loads(json.dumps(guessed, default=str))
    match = re.search(r"[Ss](\d{1,3})[ ._-]*[Ee](\d{1,4})(?:(?:-?[Ee]|-)(\d{1,4}))?", name)
    chinese = re.search(r"第\s*(\d+)\s*[集话話]", name)
    absolute = re.search(r"(?: - |\[|\bEP?\s*)(\d{1,3})(?:\]|\b)", name, re.I)
    special = re.search(r"\b(?:SP|OVA|OAD)\s*(\d{1,3})\b", name, re.I)
    if match:
        result.update(season=int(match[1]), episode=int(match[2]))
        if match[3]:
            result["episode_end"] = int(match[3])
    elif special:
        result.update(season=0, episode=int(special[1]))
    elif chinese or absolute:
        result["episode"] = int((chinese or absolute)[1])
        result["absolute"] = True
    if isinstance(result.get("episode"), list):
        episodes = result["episode"]
        result["episode"], result["episode_end"] = min(episodes), max(episodes)
    if isinstance(result.get("season"), list):
        result.pop("season")
    result.setdefault("title", Path(name).stem)
    return result


async def probe(path: Path) -> dict:
    if not shutil.which("ffprobe"):
        return {"warning": "ffprobe 不可用"}
    process = await asyncio.create_subprocess_exec("ffprobe", "-v", "error", "-show_format", "-show_streams",
        "-of", "json", str(path), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, _ = await asyncio.wait_for(process.communicate(), 30)
        return json.loads(out) if process.returncode == 0 else {"warning": "无法读取媒体信息"}
    except (TimeoutError, json.JSONDecodeError):
        if process.returncode is None:
            process.kill()
            await process.wait()
        return {"warning": "媒体信息读取超时"}
    except asyncio.CancelledError:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise


def work_ids(db, work_id: str) -> dict:
    return {v.provider: v.external_id for v in db.scalars(select(ExternalIdentity).where(
        ExternalIdentity.work_id == work_id, ExternalIdentity.scope == "work"))}


def bind_identity(db, work: Work, provider: str, external_id: str):
    if provider not in {"tmdb", "bangumi", "tvdb", "imdb"}:
        raise ValueError("不支持的元数据提供方")
    if not re.fullmatch(r"tt\d+" if provider == "imdb" else r"\d+", str(external_id)):
        raise ValueError(f"{provider} ID 格式不正确")
    existing = find_identity(db, provider, external_id, work.kind)
    if existing and existing.work_id != work.id:
        raise ValueError("该外部 ID 已绑定另一作品，请先修正原有绑定")
    if existing and existing.scope == "season":
        return
    current = db.scalar(select(ExternalIdentity).where(ExternalIdentity.work_id == work.id,
        ExternalIdentity.scope == "work", ExternalIdentity.provider == provider))
    if current:
        current.external_id = str(external_id)
    elif not existing:
        db.add(ExternalIdentity(work_id=work.id, provider=provider, kind=work.kind, external_id=str(external_id)))


def episode_status(db, work_id: str) -> list[dict]:
    from .catalog import active_episode, episode_presence
    result = []
    download_id = select(DownloadTask.id).where(DownloadTask.work_id == Episode.work_id,
        DownloadTask.season == Episode.season, DownloadTask.episode == Episode.number,
        DownloadTask.state.not_in(["failed", "cancelled", "archived"])).order_by(
        DownloadTask.created_at.desc(), DownloadTask.id.desc()).limit(1).correlate(Episode).scalar_subquery()
    download_state = select(DownloadTask.state).where(DownloadTask.id == download_id.correlate(Episode)).scalar_subquery()
    query = select(Episode, episode_presence(), download_id, download_state).where(
        Episode.work_id == work_id, active_episode()).order_by(Episode.season, Episode.number)
    for episode, present, active, task_state in db.execute(query):
        state = "collected" if present else "downloading" if active else "unknown" if not episode.air_date else "unaired" if episode.air_date > date.today().isoformat() else "missing"
        result.append({"id": episode.id, "season": episode.season, "number": episode.number, "title": episode.title,
                       "air_date": episode.air_date, "state": state, "task_state": task_state, "external_ids": episode.external_ids, "download_id": active,
                       "metadata_pending": bool(episode.source_info.get("provisional"))})
    return result


async def download_guard(root):
    """Downloader-owned files remain untouched until the explicit archive handoff."""
    from .downloaders import adapter
    blocked, warnings = set(), []
    with session() as db:
        downloaders = list(db.scalars(select(Downloader)))
        owned = {file_id for task in db.scalars(select(DownloadTask).where(DownloadTask.state != "archived"))
                 for file_id in task.details.get("file_ids", [])}
        for media in db.scalars(select(MediaFile).where(MediaFile.id.in_(owned))):
            blocked.add(media.path)
    for downloader in downloaders:
        if not downloader.enabled:
            warnings.append(f"{downloader.name} 已停用，本次不自动整理")
            continue
        try:
            async with adapter(downloader) as remote:
                for task in await remote.tasks():
                    for item in await remote.files(task["id"]):
                        remote_path = item["name"]
                        if not (remote_path.startswith(("/", "\\")) or ":" in remote_path[:3]):
                            remote_path = task.get("save_path", "").rstrip("/") + "/" + remote_path
                        try:
                            path = map_remote_path(remote_path, downloader.options.get("path_mappings", []))
                            if path.is_relative_to(root):
                                blocked.add(str(path))
                        except ValueError:
                            continue
        except Exception:
            warnings.append(f"无法核对 {downloader.name} 的文件，本次不自动整理")
    return blocked, warnings


async def scan_library(library_id: str, report):
    from .matching import auto_match_scanned, scan_hints
    with session() as db:
        library = db.get(Library, library_id)
        if not library:
            raise ValueError("媒体库不存在")
        root = checked_path(library.path, True)
        kind = library.kind
    blocked, warnings = await download_guard(root)
    bindings = {}
    with session() as db:
        for existing in db.scalars(select(MediaFile).where(MediaFile.library_id == library_id)):
            work = db.get(Work, existing.work_id) if existing.work_id else None
            if work and work.confirmed and Path(existing.path).is_relative_to(root):
                key = existing.parsed.get("folder_key") or scan_hints(Path(existing.path), root, kind)["folder_key"]
                if key in bindings and bindings[key] != work.id:
                    bindings[key] = None
                else:
                    bindings[key] = work.id
    paths = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
             and not p.name.lower().endswith(".part" + p.suffix.lower()) and not p.with_name(p.name + ".aria2").exists()
             and not any(part.startswith(".") or part.lower() in {"incomplete", "@eadir", "#recycle"} for part in p.relative_to(root).parts)]
    seen = set(blocked)
    for index, raw_path in enumerate(paths):
        path = checked_path(raw_path, True)
        seen.add(str(path))
        if str(path) in blocked:
            continue
        stat = path.stat()
        with session() as db:
            current = db.scalar(select(MediaFile).where(MediaFile.path == str(path)))
            if current and current.mtime == stat.st_mtime and current.size == stat.st_size:
                if current.state == "missing":
                    current.state = "matched" if current.work_id and db.get(Work, current.work_id).confirmed else "unmatched"
                continue
        parsed = scan_hints(path, root, kind)
        info = await probe(path)
        error = ""
        local = {}
        show = {}
        season_info = {}
        try:
            local = read_nfo(path.with_suffix(".nfo"))
            if kind == "movie":
                show = local or read_nfo(path.parent / "movie.nfo")
            else:
                season_info = read_nfo(path.parent / "season.nfo")
                for parent in [path.parent, *path.parent.parents]:
                    if not parent.is_relative_to(root):
                        break
                    if (parent / "tvshow.nfo").exists():
                        show = read_nfo(parent / "tvshow.nfo")
                        break
        except Exception as exc:
            error = f"NFO 读取失败：{exc}"
        with session() as db:
            current = db.scalar(select(MediaFile).where(MediaFile.path == str(path)))
            # Rescans must never discard a manually corrected association.
            work = db.get(Work, current.work_id) if current and current.work_id else None
            ids = show.get("ids", {})
            valid_ids = {provider: str(value) for provider, value in ids.items()
                if provider in {"tmdb", "tvdb", "imdb", "bangumi"}
                and re.fullmatch(r"tt\d+" if provider == "imdb" else r"\d+", str(value))}
            if len(valid_ids) != len(ids):
                error = error or "NFO 中有无法识别的外部 ID，请检查作品匹配"
            ids = valid_ids
            season_ids = {provider: str(value) for provider, value in season_info.get("ids", {}).items()
                if provider in {"tmdb", "bangumi"} and str(value).isdigit()}
            if not work:
                for provider, external in ids.items():
                    identity = find_identity(db, provider, external, kind)
                    if identity:
                        work = db.get(Work, identity.work_id)
                        break
            if not work:
                for provider, external in season_ids.items():
                    scoped = db.scalar(select(ExternalIdentity).where(ExternalIdentity.provider == provider,
                        ExternalIdentity.external_id == external, ExternalIdentity.kind == kind, ExternalIdentity.scope == "season"))
                    if scoped:
                        work = db.get(Work, scoped.work_id)
                        break
                    known = db.scalar(select(Season).where(Season.external_ids[provider].as_string() == external))
                    if known:
                        work = db.get(Work, known.work_id)
                        break
            if not work and not ids and bindings.get(parsed["folder_key"]):
                work = db.get(Work, bindings[parsed["folder_key"]])
            title = show.get("title") or parsed.get("title") or path.parent.name
            year_text = str(show.get("year") or parsed.get("year") or "")
            year = int(year_text) if year_text.isdigit() else None
            if not work:
                work = db.scalar(select(Work).where(Work.title == title, Work.kind == kind,
                    Work.year == year, Work.library_id == library_id, Work.confirmed.is_(False)))
            if not work:
                local_poster = next((str(parent / ("poster" + ext)) for parent in [path.parent, path.parent.parent]
                    for ext in [".jpg", ".png", ".webp"] if (parent / ("poster" + ext)).exists()), "")
                work = Work(title=title, kind=kind, year=year, library_id=library_id,
                    overview=show.get("plot", ""), poster=local_poster, confirmed=bool(ids or season_ids))
                db.add(work)
                db.flush()
                for provider, external in ids.items():
                    if provider in {"tmdb", "tvdb", "imdb", "bangumi"}:
                        bind_identity(db, work, provider, external)
            if not current:
                current = MediaFile(path=str(path), library_id=library_id, work_id=work.id,
                    season=int(local["season"]) if local.get("season", "").isdigit() else parsed.get("season"),
                    episode=int(local["episode"]) if local.get("episode", "").isdigit() else parsed.get("episode"),
                    episode_end=int(local["episodenumberend"]) if local.get("episodenumberend", "").isdigit() else parsed.get("episode_end"),
                    state="matched" if work.confirmed else "unmatched")
                db.add(current)
            parsed = {**parsed, **{key: value for key, value in current.parsed.items() if key == "manual_mapping"}} if current.parsed else parsed
            current.size, current.mtime, current.parsed, current.media_info, current.error = stat.st_size, stat.st_mtime, parsed, info, error
            if parsed["folder_key"] not in bindings or bindings[parsed["folder_key"]] == work.id:
                bindings[parsed["folder_key"]] = work.id
            else:
                bindings[parsed["folder_key"]] = None
            if current.episode is not None and current.season is not None:
                season = db.scalar(select(Season).where(Season.work_id == work.id, Season.number == current.season))
                if not season:
                    season = Season(work_id=work.id, number=current.season)
                    db.add(season)
                    db.flush()
                for provider, external in season_ids.items():
                    bind_season_identity(db, work, season, provider, external)
                for number in range(current.episode, (current.episode_end or current.episode) + 1):
                    if not db.scalar(select(Episode).where(Episode.work_id == work.id, Episode.season == current.season, Episode.number == number)):
                        db.add(Episode(work_id=work.id, season=current.season, number=number, title=local.get("title", ""), air_date=local.get("aired") or None))
        report(0.85 * (index + 1) / max(len(paths), 1), f"已扫描 {index + 1} / {len(paths)} 个文件")
    with session() as db:
        scanned_ids = list(db.scalars(select(MediaFile.id).where(MediaFile.library_id == library_id, MediaFile.path.in_(seen - blocked))))
    report(0.9, "正在自动匹配作品与季集")
    matching = await auto_match_scanned(scanned_ids)
    with session() as db:
        for media in db.scalars(select(MediaFile).where(MediaFile.library_id == library_id)):
            if media.path not in seen and Path(media.path).is_relative_to(root):
                media.state = "missing"
        db.get(Library, library_id).last_scan = now()
        if db.get(Library, library_id).auto_organize and not warnings:
            from .jobs import enqueue
            from .organizer import make_plan
            pending = list(db.scalars(select(MediaFile).where(MediaFile.library_id == library_id, MediaFile.state == "matched")))
            for media in pending:
                if media.path not in seen or media.path in blocked:
                    continue
                work = db.get(Work, media.work_id) if media.work_id else None
                if not work or not work.confirmed:
                    continue
                plan = make_plan(db, [media.id])
                if plan.entries[0]["status"] == "conflict":
                    media.error = plan.entries[0]["error"]
                else:
                    enqueue(db, "organize", {"plan_id": plan.id})
    return {"files": len(paths), "skipped_downloads": len(blocked), "warnings": warnings, **matching}
