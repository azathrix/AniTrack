"""Website episode discovery shared by one-shot completion and scheduled following."""
import re
import hashlib

import httpx
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import load_only

from .db import get_setting, session, set_setting
from .media import parse_name
from .models import DownloadTask, Episode, EpisodeMapping, Library, MediaFile, Rule, Season, Subscription, Work, now
from .resources import resource_provider
from .schemas import DownloadInput, WebsiteInput


def next_due(item, at=None):
    at = at or datetime.now(timezone.utc)
    if item.schedule_kind == "daily":
        local = at.astimezone(ZoneInfo(item.timezone))
        return (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
    return (at + timedelta(minutes=item.interval_minutes)).isoformat()


def advance_schedule(item, at=None):
    at = at or datetime.now(timezone.utc)
    if not item.next_check or datetime.fromisoformat(item.next_check) <= at:
        item.next_check = next_due(item, at)


def validate_target(db, data):
    from .source_library import assert_source_owner
    work, library, rule = db.get(Work, data.work_id), db.get(Library, data.library_id), db.get(Rule, data.rule_id)
    if not work or not work.confirmed:
        raise ValueError("请先确认作品身份")
    if not library or library.kind != work.kind:
        raise ValueError("请选择类型匹配的媒体库")
    if not rule or not rule.enabled:
        raise ValueError("来源不存在或已停用，请重新选择")
    if not data.source or len(data.source) > 4096:
        raise ValueError("请选择有效的作品页面")
    assert_source_owner(db, data.rule_id, data.source, data.work_id)
    return work, library, rule


def mapping_source(data):
    # Two seasons can reuse episode 1 on the same site. Page-scoped corrections
    # must not overwrite one another; legacy rule-wide mappings remain fallback.
    return f"kazumi:{data.rule_id}:{hashlib.sha256(data.source.encode()).hexdigest()[:16]}:{data.season}"


def episode_mapping(db, data):
    mapping = {m.source_episode: (m.season, m.episode) for m in db.scalars(select(EpisodeMapping).where(
        EpisodeMapping.work_id == data.work_id, EpisodeMapping.source == "kazumi:" + data.rule_id,
        EpisodeMapping.season == data.season))}
    mapping.update({m.source_episode: (m.season, m.episode) for m in db.scalars(select(EpisodeMapping).where(
        EpisodeMapping.work_id == data.work_id, EpisodeMapping.source == mapping_source(data)))})
    return mapping


async def website_snapshot(data: WebsiteInput):
    with session() as db:
        work, _, rule = validate_target(db, data)
        mapping = episode_mapping(db, data)
    roads = await resource_provider(rule.document).chapters(data.source)
    if data.road >= len(roads):
        raise ValueError("原播放线路不存在，请重新绑定")
    road = roads[data.road]
    if data.road_name and data.road_name != road["name"]:
        raise ValueError("播放线路已变化，请重新绑定")
    return map_website_road(work.kind, data, road, mapping)


def map_website_road(kind, data, road, mapping):
    if kind == "movie":
        entries = [{"id": str(index), "title": entry["title"], "url": entry["url"],
            "source_id": entry.get("id", ""), "source_episode": None, "season": None, "episode": None,
            "state": "unmapped" if re.search(r"预告|預告|花絮|先导|先導|trailer|teaser|\bPV\b|\bCM\b", entry["title"], re.I) else "missing",
            "reason": ""} for index, entry in enumerate(road["episodes"])]
        main = [entry for entry in entries if entry["state"] == "missing"]
        multipart = len(main) > 1 and any(re.search(r"上[部集篇]|下[部集篇]|\b(?:part|cd)\s*\d", entry["title"], re.I) for entry in main)
        for entry in entries:
            if entry["state"] == "unmapped":
                entry["reason"] = "预告或花絮，不自动下载"
            elif multipart:
                entry.update(state="unmapped", reason="电影包含多个条目，请选择其他线路")
        return {"road_name": road["name"], "entries": entries}
    entries, seen = [], set()
    for index, source in enumerate(road["episodes"]):
        parsed = parse_name(source["title"])
        number, reason = parsed.get("episode"), ""
        if re.search(r"预告|預告|花絮|先导|先導|trailer|teaser|\bPV\b|\bCM\b", source["title"], re.I):
            reason = "预告或花絮，不自动下载"
        elif number is None:
            reason = "集号不明，请修正映射"
        elif parsed.get("episode_end") not in {None, number}:
            reason = "合集需手动确认"
        mapping_key = str(number) if number is not None else "title:" + source["title"]
        target_season, target_episode = mapping.get(mapping_key, (parsed.get("season", data.season),
            number + data.episode_offset if number is not None else None))
        if mapping_key in mapping and reason == "集号不明，请修正映射":
            reason = ""
        if mapping_key in data.mappings:
            target_season, target_episode = data.season, data.mappings[mapping_key]
            if reason == "集号不明，请修正映射":
                reason = ""
        if target_season != data.season or (target_episode is not None and target_episode < 0):
            reason = reason or "不属于目标季或集号无效"
        if target_episode in seen:
            reason = reason or "与另一条目对应同一集"
        if not reason:
            seen.add(target_episode)
        entries.append({"id": str(index), "title": source["title"], "url": source["url"], "source_id": source.get("id", ""), "source_episode": number,
            "season": target_season, "episode": target_episode, "state": "unmapped" if reason else "missing", "reason": reason})
    if not any(e["state"] == "missing" for e in entries):
        # Completion can still expose unknown titles for manual mapping. Creating
        # a follower with this snapshot must not silently use a zero baseline.
        return {"road_name": road["name"], "entries": entries, "unconfirmed": True}
    return {"road_name": road["name"], "entries": entries}


def playback_chapters(db, work_id, rule_id, source, season, roads):
    from .source_library import source_binding
    bound = source_binding(db, rule_id, source, work_id, season)
    work = db.get(Work, work_id)
    if not work or work.kind != "tv" or not bound or bound["ambiguous"]:
        return roads
    data = WebsiteInput(**bound["binding"])
    mapping = episode_mapping(db, data)
    # Playback and downloads must use the same confirmed numbering rules.
    return [{**road, "episodes": [{**original,
        **({"local_season": entry["season"], "local_episode": entry["episode"]} if entry["state"] == "missing" else {})}
        for original, entry in zip(road["episodes"], map_website_road(work.kind, data, road, mapping)["entries"])]}
        for road in roads]


def availability(db, data, entries, *, recover=False):
    from .transfers import recoverable
    movie = db.get(Work, data.work_id).kind == "movie"
    files = list(db.scalars(select(MediaFile).options(load_only(MediaFile.id, MediaFile.season,
        MediaFile.episode, MediaFile.episode_end)).where(MediaFile.work_id == data.work_id, MediaFile.state != "missing")))
    tasks = [t for t in db.scalars(select(DownloadTask).where(DownloadTask.work_id == data.work_id))
             if not (recover and recoverable(t))]
    result = []
    for item in entries:
        item = dict(item)
        if item["state"] == "missing":
            n = item["episode"]
            if (movie and files) or (not movie and any(f.season == data.season and f.episode is not None and f.episode <= n <= (f.episode_end or f.episode) for f in files)):
                item.update(state="collected", reason="已收录")
            elif existing := next((t for t in tasks if movie or (t.season == data.season and t.episode == n)), None):
                item.update(state=existing.state, task_id=existing.id, reason="已有下载记录；失败或取消的任务请在下载页重试")
        result.append(item)
    return result


def enqueue_website_episode(db, data, item, origin="resource"):
    work, _, rule = validate_target(db, data)
    if work.kind == "movie":
        return enqueue_source_download(db, data, item, work, origin)
    season = db.scalar(select(Season).where(Season.work_id == work.id, Season.number == data.season))
    if not season:
        db.add(Season(work_id=work.id, number=data.season, title=f"第 {data.season} 季"))
    episode = db.scalar(select(Episode).where(Episode.work_id == work.id, Episode.season == data.season, Episode.number == item["episode"]))
    evidence = {"rule_id": rule.id, "source": data.source, "url": item["url"], "observed_at": now()}
    if not episode:
        episode = Episode(work_id=work.id, season=data.season, number=item["episode"], title=item["title"],
            source_info={"provisional": True, **evidence})
        db.add(episode)
    else:
        if episode.source_info.get("metadata_retired"):
            episode.source_info = {"provisional": True}
            episode.air_date = None
        episode.source_info = {**episode.source_info, **evidence}
    source_number = str(item["source_episode"]) if item["source_episode"] is not None else "title:" + item["title"]
    if source_number in data.mappings:
        mapping = db.scalar(select(EpisodeMapping).where(EpisodeMapping.work_id == work.id,
            EpisodeMapping.source == mapping_source(data), EpisodeMapping.source_episode == source_number))
        if not mapping:
            mapping = EpisodeMapping(work_id=work.id, source=mapping_source(data), source_episode=source_number)
            db.add(mapping)
        mapping.season, mapping.episode = data.season, item["episode"]
    db.flush()
    return enqueue_source_download(db, data, item, work, origin)


def enqueue_source_download(db, data, item, work, origin):
    from .transfers import enqueue_download
    task, created = enqueue_download(db, DownloadInput(origin=origin, work_id=work.id, library_id=data.library_id,
        season=data.season if work.kind == "tv" else None, episode=item["episode"],
        title=work.title if work.kind == "movie" else f"{work.title} · {item['title']}", uri=item["url"],
        resource_type="page", rule_id=data.rule_id, builtin=True), recover=origin == "resource")
    if created:
        task.details = {**task.details, "source_selection": {"source": data.source, "road": data.road,
            "road_name": data.road_name, "episode_id": item.get("source_id", ""), "title": item["title"]}}
    return task, created


def binding_from(data, snapshot):
    return {**data.model_dump(exclude={"work_id", "library_id", "season"}), "road_name": snapshot["road_name"],
        "anchors": [{"episode": e["episode"], "url": e["url"]} for e in snapshot["entries"] if e["state"] == "missing"][:3]}


def alternatives(db, sub):
    from .source_library import website_sources
    return [WebsiteInput(**{**source, "work_id": sub.work_id, "library_id": sub.library_id}).model_dump()
            for source in website_sources(db, sub.work_id) if source.get("season") == sub.season
            and any(source.get(k) != sub.binding.get(k) for k in ("rule_id", "source", "road"))]


def download_backup(db, task):
    selection = task.details.get("source_selection")
    if not selection or task.episode is None or task.state in {"paused", "pausing", "cancelled"}:
        return None
    candidates = db.scalars(select(Subscription).filter_by(work_id=task.work_id, season=task.season,
        library_id=task.library_id, kind="kazumi", enabled=True))
    for sub in candidates:
        if (sub.binding.get("rule_id") != task.details.get("rule_id")
                or any(sub.binding.get(k) != selection.get(k) for k in ("source", "road"))):
            continue
        backup = get_setting(db, "backup_source:" + sub.id)
        if backup.get("primary") == sub.binding and backup.get("source") in alternatives(db, sub):
            return backup
    return None


async def switch_download_source(task_id, reason):
    from .resources import resource_key
    from .transfers import reset_source
    with session() as db:
        task = db.get(DownloadTask, task_id)
        backup = download_backup(db, task)
        if not backup:
            return False
        data = WebsiteInput(**backup["source"])
        episode, original = task.episode, task.uri
    try:
        snapshot = await website_snapshot(data)
    except (ValueError, OSError, httpx.HTTPError):
        return False
    valid = [e for e in snapshot["entries"] if e["state"] == "missing"]
    matches = [e for e in valid if e["episode"] == episode]
    if snapshot.get("unconfirmed") or len(matches) != 1 or not any(
            {"episode": e["episode"], "url": e["url"]} in backup["anchors"] for e in valid):
        return False
    entry = matches[0]
    key = resource_key(entry["url"])
    with session(immediate=True) as db:
        task = db.get(DownloadTask, task_id)
        if (task.uri != original or task.episode != episode or download_backup(db, task) != backup
                or db.scalar(select(DownloadTask.id).filter_by(resource_key=key))):
            return False
        task.error = reason
        reset_source(task)
        task.uri, task.resource_key, task.error = entry["url"], key, ""
        task.details = {**task.details, "rule_id": data.rule_id, "resource_type": "page",
            "source_selection": {"source": data.source, "road": data.road, "road_name": snapshot["road_name"],
                "episode_id": entry.get("source_id", ""), "title": entry["title"]}}
    return True


async def check_website(identity):
    with session() as db:
        item = db.get(Subscription, identity)
        if not item or not item.enabled:
            return {"skipped": True}
        data = WebsiteInput(work_id=item.work_id, library_id=item.library_id, season=item.season, **item.binding)
        baseline, binding = item.baseline, item.binding
        backup = get_setting(db, "backup_source:" + identity)
    fallback = False
    primary = data
    try:
        snapshot = await website_snapshot(data)
        if snapshot.get("unconfirmed"):
            raise ValueError("没有可确认的正片集号，请修正映射后再检查追番")
        anchors = binding.get("anchors") if baseline is not None else None
        if anchors and not any(e["state"] == "missing" and e["episode"] == a["episode"] and e["url"] == a["url"]
                               for e in snapshot["entries"] for a in anchors):
            raise ValueError("原线路的剧集链接已变化，无法确认线路身份，请重新绑定")
    except (ValueError, OSError, TimeoutError, httpx.HTTPError):
        if not backup or baseline is None or backup["primary"] != binding:
            raise
        data = WebsiteInput(**backup["source"])
        if (data.work_id, data.library_id, data.season) != (primary.work_id, primary.library_id, primary.season):
            raise
        fallback = True
        snapshot = await website_snapshot(data)
        anchors = backup["anchors"]
    valid = [e for e in snapshot["entries"] if e["state"] == "missing"]
    added = 0
    with session() as db:
        item = db.get(Subscription, identity)
        if not item or not item.enabled:
            return {"skipped": True}
        # The website request can outlive a source, season or library change.
        # Never submit the old snapshot into the newly configured subscription.
        if (item.work_id, item.library_id, item.season, item.baseline, item.binding) != (
                data.work_id, data.library_id, data.season, baseline, binding):
            return {"skipped": True}
        if snapshot.get("unconfirmed"):
            raise ValueError("没有可确认的正片集号，请修正映射后再检查追番")
        if fallback:
            if backup["source"] not in alternatives(db, item):
                raise ValueError("备用来源已移除，请重新设置")
        if fallback and backup != get_setting(db, "backup_source:" + identity):
            return {"skipped": True}
        if baseline is not None and anchors:
            current = {e["episode"]: e["url"] for e in valid}
            if not any(current.get(a["episode"]) == a["url"] for a in anchors):
                raise ValueError("原线路的剧集链接已变化，无法确认线路身份，请重新绑定")
        if baseline is None:
            item.baseline = max((e["episode"] for e in valid), default=0)
            item.binding = binding_from(data, snapshot)
            item.last_result = f"已建立追踪起点：第 {item.baseline} 集；旧集请使用补全本季"
        else:
            for entry in availability(db, data, valid):
                if entry["episode"] > baseline and entry["state"] == "missing":
                    _, created = enqueue_website_episode(db, data, entry, "subscription")
                    added += int(created)
            item.last_result = f"新增 {added} 个下载；只追踪第 {baseline} 集之后的更新"
        item.last_checked = now()
        advance_schedule(item)
        from .airing import season_airing
        status = season_airing(db, item.work_id, item.season)
        final_episode = status.get("final_episode")
        if status.get("ended") and final_episode and any(e["episode"] == final_episode for e in valid):
            set_setting(db, "subscription_completed:" + item.id, {"completed": True})
            item.enabled = False
            item.next_check = None
            item.last_result = f"本季已完结；新增 {added} 个下载"
        set_setting(db, "tracking:" + identity, {"latest": max((e["episode"] for e in valid), default=None),
            "fallback": fallback, "error": ""})
        if fallback:
            item.last_result = "已使用备用来源 · " + item.last_result
    return {"added": added, "baseline_initialized": baseline is None}


async def refresh_pending_metadata(work_id):
    from .media import work_ids
    from .nfo import write_nfo
    from .paths import checked_path
    from .providers import PROVIDERS, force_refresh, metadata_source, save_metadata
    from .identities import bangumi_bindings
    with session() as db:
        work = db.get(Work, work_id)
        if not work:
            return {"updated": 0}
        policy = metadata_source(db, work_id)
        provider = policy.get("provider")
        identity = work_ids(db, work_id).get(provider)
        bindings = bangumi_bindings(db, work_id) if work.kind == "tv" else {}
        requests = [("bangumi", value, part["season"]) for value, part in bindings.items()]
        if identity and not (provider == "bangumi" and identity in bindings):
            requests.insert(0, (provider, identity, policy.get("season", 1)))
        pending = {(e.season, e.number) for e in db.scalars(select(Episode).where(Episode.work_id == work_id))
                   if e.source_info.get("provisional")}
    if not requests or provider not in PROVIDERS:
        return {"updated": 0}
    token = force_refresh.set(True)
    try:
        results = []
        for source, external_id, number in requests:
            try:
                metadata = await PROVIDERS[source]().detail(external_id, work.kind)
                results.append((source, external_id, number, metadata, ""))
            except Exception as exc:
                results.append((source, external_id, number, None, str(exc)))
    finally:
        force_refresh.reset(token)
    with session() as db:
        if not db.get(Work, work_id):
            return {"updated": 0}
        key = "metadata_refresh:" + work_id
        status = get_setting(db, key)
        statuses = dict(status.get("sources", {}))
        successes, errors, applied = 0, [], 0
        for source, external_id, number, metadata, error in results:
            # Check each binding independently, including its episode mapping. An edit to
            # another season must not discard a successful response for this one.
            if source == "bangumi" and external_id in bindings:
                if bangumi_bindings(db, work_id).get(external_id) != bindings[external_id]:
                    continue
            elif metadata_source(db, work_id).get("provider") != provider or work_ids(db, work_id).get(provider) != identity:
                continue
            applied += 1
            source_key = f"{source}:{external_id}"
            if metadata is not None:
                try:
                    with db.begin_nested():
                        save_metadata(db, metadata, work_id, refresh=True, target_season=number,
                            binding_mode="add", episode_offset=bindings.get(external_id, {}).get("episode_offset"))
                    successes += 1
                    error = metadata.get("related_warning", "")
                except Exception as exc:
                    error = str(exc)
            previous = statuses.get(source_key, {})
            statuses[source_key] = {**previous, "provider": source, "external_id": external_id,
                "season": number, "checked_at": now(), "error": error}
            if metadata is not None and not error:
                statuses[source_key]["updated_at"] = now()
            if error:
                errors.append(f"第 {number} 季 {source} {external_id}：{error}")
        if not applied:
            return {"updated": 0}
        from .airing import season_airing
        from .jobs import enqueue
        for subscription in db.scalars(select(Subscription).where(Subscription.work_id == work_id, Subscription.kind == "kazumi")):
            if season_airing(db, work_id, subscription.season).get("ended"):
                if subscription.enabled:
                    enqueue(db, "subscription", {"subscription_id": subscription.id})
        set_setting(db, key, {**status, "sources": statuses,
            **({"updated_at": now()} if successes else {}), "error": "；".join(errors)})
        updated = {(e.season, e.number): e for e in db.scalars(select(Episode).where(Episode.work_id == work_id))
                   if (e.season, e.number) in pending and not e.source_info.get("provisional")}
        for media in db.scalars(select(MediaFile).where(MediaFile.work_id == work_id, MediaFile.state == "organized")):
            episode = updated.get((media.season, media.episode))
            if not episode or media.episode_end not in {None, media.episode}:
                continue
            target = checked_path(media.path, True).with_suffix(".nfo")
            write_nfo(target, "episodedetails", {"title": episode.title, "season": episode.season,
                "episode": episode.number, "aired": episode.air_date, "plot": episode.overview}, episode.external_ids)
    if not successes and errors:
        raise ValueError("；".join(errors))
    return {"updated": len(updated)}
