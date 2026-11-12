"""Conservative scan matching; file moves are never part of matching."""
import re
import unicodedata

from sqlalchemy import delete, select

from .catalog import active_episode
from .db import session
from .models import DownloadTask, Episode, EpisodeMapping, ExternalIdentity, MediaFile, Season, Subscription, Work


def normalized_title(value):
    return "".join(c for c in unicodedata.normalize("NFKC", str(value)).casefold() if c.isalnum())


def season_number(folder):
    match = re.fullmatch(r"(?:season\s*|s)(\d{1,3})", folder, re.I)
    chinese = re.fullmatch(r"第\s*([零一二三四五六七八九十百两\d]+)\s*季", folder)
    if match:
        return int(match[1])
    if chinese:
        number = chinese[1]
        if number.isdigit():
            return int(number)
        digits = {c: i for i, c in enumerate("零一二三四五六七八九")}
        digits["两"] = 2
        if "百" not in number:
            left, separator, right = number.partition("十")
            return ((digits.get(left, 1) * 10 + digits.get(right, 0)) if separator else digits.get(number))
    if folder.casefold() in {"specials", "special", "特别篇", "特別篇"}:
        return 0
    return None


def scan_hints(path, root, kind):
    from .media import parse_name
    parsed = parse_name(path.name)
    relative = path.relative_to(root)
    series_root = path.parent
    folder_season = None
    for index, part in enumerate(relative.parts[:-1]):
        value = season_number(part)
        if value is not None:
            folder_season = value
            series_root = root.joinpath(*relative.parts[:index])
            break
    if parsed.get("season") is None and folder_season is not None:
        parsed["season"] = folder_season
    if series_root != root:
        folder = parse_name(series_root.name)
        if not parsed.get("title") or str(parsed["title"]).isdigit():
            parsed["title"] = folder["title"]
        if not parsed.get("year") and folder.get("year"):
            parsed["year"] = folder["year"]
    parsed["folder_key"] = (str(path.with_suffix("")) if kind == "movie" else str(series_root)
        if series_root != root else str(root / (normalized_title(parsed["title"]) + str(parsed.get("year", "")))))
    ids = re.findall(r"\[(?:tmdbid|tmdb)[- =](\d+)\]", str(relative), re.I)
    if ids:
        parsed["tmdb_hint"] = ids[-1]
    return parsed


async def auto_match_scanned(file_ids):
    from .providers import PROVIDERS, save_metadata
    with session() as db:
        work_ids = set(db.scalars(select(MediaFile.work_id).where(MediaFile.id.in_(file_ids)))) - {None}
    matched, errors = 0, []
    for identity in sorted(work_ids):
        with session() as db:
            work = db.get(Work, identity)
            if not work or work.confirmed:
                continue
            title, year, kind, library_id = work.title, work.year, work.kind, work.library_id
            own_files = list(db.scalars(select(MediaFile).where(MediaFile.work_id == identity)))
            hints = {str(f.parsed["tmdb_hint"]) for f in own_files if f.parsed.get("tmdb_hint")}
        try:
            provider = PROVIDERS["tmdb"]()
            if len(hints) > 1:
                raise ValueError("文件中的 TMDB ID 不一致，请拆分或手动匹配")
            if hints:
                external_id = next(iter(hints))
            else:
                candidates = await provider.search(title, kind)
                exact = {str(item["external_id"]): item for item in candidates
                    if item.get("kind") == kind and normalized_title(title) in {
                        normalized_title(item.get("title", "")), normalized_title(item.get("original_title", ""))}
                    and (not year or item.get("year") == year)}
                if not exact:
                    raise ValueError("没有名称和年份明确一致的结果，请手动匹配")
                if len(exact) != 1:
                    raise ValueError("存在多个同名候选，请手动确认作品 ID")
                external_id = next(iter(exact))
            detail = await provider.detail(external_id, kind)
            if detail["kind"] != kind or str(detail.get("external_ids", {}).get("tmdb")) != external_id:
                raise ValueError("元数据返回的类型或 ID 不一致")
            with session() as db:
                work = db.get(Work, identity)
                # A manual match may have completed while the remote request ran.
                if not work or work.confirmed:
                    continue
                existing = db.scalar(select(ExternalIdentity).where(ExternalIdentity.provider == "tmdb",
                    ExternalIdentity.kind == kind, ExternalIdentity.scope == "work", ExternalIdentity.external_id == external_id))
                target_id = existing.work_id if existing else identity
                target = db.get(Work, target_id)
                if not target.confirmed:
                    target = save_metadata(db, detail, target_id, library_id)
                for media in db.scalars(select(MediaFile).where(MediaFile.work_id == identity)):
                    media.work_id = target.id
                    if media.state == "unmatched":
                        media.state = "matched"
                    if media.error.startswith("自动匹配："):
                        media.error = ""
                db.flush()
                if target_id != identity and not any(db.scalar(select(model.id).where(model.work_id == identity))
                        for model in [Subscription, DownloadTask, EpisodeMapping]):
                    for model in [Episode, Season, ExternalIdentity]:
                        db.execute(delete(model).where(model.work_id == identity))
                    db.delete(work)
            matched += 1
        except Exception as error:
            import httpx
            message = "元数据服务暂时无法连接，请检查网络或稍后重新扫描" if isinstance(error, httpx.HTTPError) else str(error)
            errors.append(f"{title}：{message}")
            with session() as db:
                work = db.get(Work, identity)
                if work and not work.confirmed:
                    for media in db.scalars(select(MediaFile).where(MediaFile.work_id == identity)):
                        if not media.error or media.error.startswith("自动匹配："):
                            media.error = "自动匹配：" + message
    # Absolute episode numbers only become season numbers with an explicit mapping
    # or a single known season whose episode structure contains the file.
    with session() as db:
        for media in db.scalars(select(MediaFile).where(MediaFile.id.in_(file_ids))):
            work = db.get(Work, media.work_id) if media.work_id else None
            if not work or not work.confirmed or work.kind != "tv" or media.season is not None or media.episode is None or media.parsed.get("manual_mapping"):
                continue
            mapping = db.scalar(select(EpisodeMapping).where(EpisodeMapping.work_id == work.id,
                EpisodeMapping.source == "absolute", EpisodeMapping.source_episode == str(media.episode)))
            if mapping and (media.episode_end is None or media.episode_end == media.episode):
                media.season, media.episode = mapping.season, mapping.episode
                continue
            seasons = list(db.scalars(select(Season.number).where(Season.work_id == work.id, Season.number > 0)))
            if len(seasons) == 1:
                known = set(db.scalars(select(Episode.number).where(Episode.work_id == work.id, Episode.season == seasons[0], active_episode())))
                if all(number in known for number in range(media.episode, (media.episode_end or media.episode) + 1)):
                    media.season = seasons[0]
    return {"automatically_matched": matched, "matching_errors": errors}
