from datetime import datetime, timezone

from sqlalchemy import select

from .db import session
from .media import episode_status
from .models import DownloadTask, EpisodeMapping, Feed, Resource, Subscription, Work, now
from .resources import refresh_feed
from .schemas import DownloadInput
from .transfers import enqueue_download


def evaluate_resource(db, subscription, resource):
    work = db.get(Work, subscription.work_id)
    filters = subscription.filters
    name = resource.title.casefold()
    keywords = filters.get("include", [])
    if isinstance(keywords, str):
        keywords = [k.strip() for k in keywords.split(",") if k.strip()]
    excludes = filters.get("exclude", [])
    if isinstance(excludes, str):
        excludes = [k.strip() for k in excludes.split(",") if k.strip()]
    reason = ""
    feed = db.get(Feed, resource.feed_id) if resource.feed_id else None
    if feed and not feed.enabled:
        reason = "RSS 来源已停用"
    elif filters.get("feed_ids") and resource.feed_id not in filters["feed_ids"]:
        reason = "不在选择的 RSS 来源中"
    elif keywords and not all(k.casefold() in name for k in keywords):
        reason = "未包含指定关键词"
    elif not keywords and not any(t.casefold() in name for t in [work.title, work.original_title] if t):
        reason = "作品名称不匹配"
    elif any(k.casefold() in name for k in excludes):
        reason = "命中排除关键词"
    elif filters.get("resolution") and str(filters["resolution"]) not in name:
        reason = "清晰度不符合设置"
    elif filters.get("group") and filters["group"].casefold() not in name:
        reason = "字幕组不符合设置"
    parsed = resource.parsed
    episode, season = parsed.get("episode"), parsed.get("season", subscription.season)
    if parsed.get("episode_end"):
        reason = reason or "合集需要在下载详情中确认文件选择"
    if episode is None:
        reason = reason or "无法确定集号，需手动匹配"
    else:
        mapping = db.scalar(select(EpisodeMapping).where(EpisodeMapping.work_id == work.id,
            EpisodeMapping.source == "absolute", EpisodeMapping.source_episode == str(episode)))
        if mapping:
            season, episode = mapping.season, mapping.episode
        else:
            episode += int(filters.get("episode_offset", 0))
        if season != subscription.season:
            reason = reason or "不属于订阅的季"
        state = next((e["state"] for e in episode_status(db, work.id) if e["season"] == season and e["number"] == episode), "unknown")
        reasons = {"collected": "已收录", "downloading": "正在下载", "unaired": "尚未播出", "unknown": "缺少已确认的分集或播出日期"}
        reason = reason or reasons.get(state, "")
        if db.scalar(select(DownloadTask).where(DownloadTask.work_id == work.id,
                DownloadTask.season == season, DownloadTask.episode == episode)):
            reason = reason or "已有下载记录；失败任务请在下载页重试"
    return {"resource_id": resource.id, "title": resource.title, "uri": resource.uri, "season": season,
            "episode": episode, "accepted": not reason, "reason": reason or "符合条件，可以下载"}


def preview_subscription(db, subscription):
    return [evaluate_resource(db, subscription, row) for row in db.scalars(select(Resource).order_by(Resource.created_at.desc()).limit(500))]


async def check_subscription(identity, report):
    from .websites import advance_schedule, check_website
    with session() as db:
        subscription = db.get(Subscription, identity)
        if not subscription or not subscription.enabled:
            return {"skipped": True}
        filters = subscription.filters
        website = subscription.kind == "kazumi"
        feeds = [] if website else list(db.scalars(select(Feed).where(Feed.enabled.is_(True))))
    if website:
        return await check_website(identity)
    for feed in feeds:
        if filters.get("feed_ids") and feed.id not in filters["feed_ids"]:
            continue
        if feed.last_checked and (datetime.now(timezone.utc) - datetime.fromisoformat(feed.last_checked)).total_seconds() < 300:
            continue
        try:
            await refresh_feed(feed.id)
        except Exception as exc:
            with session() as db:
                db.get(Feed, feed.id).error = str(exc)
    added, errors = 0, []
    with session() as db:
        subscription = db.get(Subscription, identity)
        if not subscription or not subscription.enabled:
            return {"skipped": True}
        candidates = preview_subscription(db, subscription)
        for candidate in candidates:
            if not candidate["accepted"]:
                continue
            _, created = enqueue_download(db, DownloadInput(origin="subscription", downloader_id=subscription.downloader_id,
                library_id=subscription.library_id, work_id=subscription.work_id, season=candidate["season"],
                episode=candidate["episode"], title=candidate["title"], uri=candidate["uri"]))
            added += int(created)
    with session() as db:
        subscription = db.get(Subscription, identity)
        if not subscription or not subscription.enabled:
            return {"added": added, "errors": errors}
        from .db import get_setting, set_setting
        if get_setting(db, "tracking:" + identity).get("error"):
            set_setting(db, "tracking:" + identity, {})
        subscription.last_checked = now()
        advance_schedule(subscription)
        subscription.last_result = f"新增 {added} 个下载" + ("；" + "；".join(errors) if errors else "")
    return {"added": added, "errors": errors}

