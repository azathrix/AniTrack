import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends
from sqlalchemy import case, func, select

from .api_helpers import get, row
from .catalog import episode_presence, work_views
from .db import get_setting, session, set_setting
from .jobs import enqueue
from .models import Downloader, Episode, Library, Setting, Subscription, Work
from .schemas import SubscriptionInput, WebsiteInput
from .security import require_admin
from .subscriptions import preview_subscription

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_admin)])


@router.get("/subscriptions")
def subscriptions():
    from .catalog import active_episode
    with session() as db:
        result = []
        items = list(db.scalars(select(Subscription).order_by(Subscription.created_at.desc())))
        if not items:
            return result
        ids = {item.work_id for item in items}
        works = {work["id"]: work for work in work_views(db, list(db.scalars(select(Work).where(Work.id.in_(ids)))))}
        counts = {(identity, season): (total, collected) for identity, season, total, collected in db.execute(
            select(Episode.work_id, Episode.season, func.count(), func.sum(case((episode_presence(), 1), else_=0)))
            .where(Episode.work_id.in_(ids), active_episode()).group_by(Episode.work_id, Episode.season))}
        statuses = {setting.key: setting.value for setting in db.scalars(select(Setting).where(
            Setting.key.in_([prefix + item.id for item in items for prefix in ("subscription_completed:", "tracking:")])))}
        for item in items:
            total, collected = counts.get((item.work_id, item.season), (0, 0))
            status = statuses.get("subscription_completed:" + item.id, {})
            completed = bool(status.get("completed"))
            result.append({**row(item), "work": works[item.work_id],
                "tracking": statuses.get("tracking:" + item.id, {}), "completed": completed,
                "cancelled": bool(status.get("cancelled")) or (not item.enabled and not completed),
                "season_collected": collected, "season_total": total,
                "next_check": (item.next_check or ((datetime.fromisoformat(item.last_checked) + timedelta(minutes=item.interval_minutes)).isoformat() if item.last_checked else None)) if item.enabled else None})
        return result


def check_subscription_input(db, data):
    from .airing import season_airing
    if data.kind == "kazumi" and data.enabled and season_airing(db, data.work_id, data.season).get("ended"):
        raise ValueError("本季已完结，请使用补全资源")
    work = get(db, Work, data.work_id)
    if not work.confirmed:
        raise ValueError("请先确认作品匹配")
    if data.kind == "kazumi" and work.kind == "movie":
        raise ValueError("电影请直接下载，无需追番")
    try:
        ZoneInfo(data.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("请选择有效的 IANA 时区")
    if data.kind == "rss":
        get(db, Downloader, data.downloader_id)
        if data.filters.get("kazumi") or data.binding:
            raise ValueError("RSS 与网站追番请分别创建")
    library = get(db, Library, data.library_id)
    if library.kind != work.kind:
        raise ValueError("媒体库类型不匹配")


@router.post("/subscriptions")
async def create_subscription(data: SubscriptionInput):
    from .websites import binding_from, next_due, website_snapshot
    from .source_library import save_website_source, source_key
    snapshot = None
    if "timezone" not in data.model_fields_set:
        data.timezone = os.getenv("TZ") or "Asia/Hong_Kong"
    with session() as db:
        check_subscription_input(db, data)
    if data.kind == "kazumi":
        website = WebsiteInput(work_id=data.work_id, library_id=data.library_id, season=data.season, **data.binding)
        snapshot = await website_snapshot(website)
        if snapshot.get("unconfirmed"):
            raise ValueError("无法建立追踪起点，请先在补全预览中修正集数映射")
        data.downloader_id = None
        if "schedule_kind" not in data.model_fields_set:
            data.schedule_kind = "daily"
    with session(immediate=True) as db:
        item = None
        if data.kind == "kazumi":
            for existing in db.scalars(select(Subscription).where(Subscription.kind == "kazumi",
                    Subscription.work_id == data.work_id, Subscription.season == data.season)):
                if source_key(existing.binding.get("rule_id"), existing.binding.get("source", "")) != source_key(data.binding.get("rule_id"), data.binding.get("source", "")):
                    continue
                if existing.enabled:
                    return row(existing)
                item = item or existing
        if item is None:
            item = Subscription(**data.model_dump())
        else:
            for key, value in data.model_dump().items():
                setattr(item, key, value)
        if snapshot:
            if item.id:
                set_setting(db, "backup_source:" + item.id, {})
            item.binding = binding_from(website, snapshot)
            item.baseline = max((e["episode"] for e in snapshot["entries"] if e.get("episode") is not None and e["state"] != "unmapped"), default=0)
            item.next_check = next_due(item)
            item.last_result = f"从第 {item.baseline} 集之后追踪"
            save_website_source(db, website)
        db.add(item)
        db.flush()
        if snapshot:
            set_setting(db, "tracking:" + item.id, {"latest": item.baseline})
        if item.kind == "kazumi" and item.enabled:
            set_setting(db, "subscription_completed:" + item.id, {"completed": False})
        return row(item)


@router.put("/subscriptions/{identity}")
async def edit_subscription(identity: str, data: SubscriptionInput):
    from .websites import binding_from, next_due, validate_target, website_snapshot
    from .source_library import save_website_source, source_key
    with session() as db:
        check_subscription_input(db, data)
        item = get(db, Subscription, identity)
        if item.kind != data.kind:
            raise ValueError("追番方式不能直接切换，请新建对应类型的订阅")
        mapping_keys = ("rule_id", "source", "road", "road_name", "episode_offset", "mappings")
        rebind = item.kind == "kazumi" and (any(item.binding.get(key) != data.binding.get(key) for key in mapping_keys)
            or item.season != data.season or item.work_id != data.work_id or (data.enabled and not item.enabled))
        schedule_changed = (item.schedule_kind, item.timezone, item.interval_minutes) != (data.schedule_kind, data.timezone, data.interval_minutes)
    snapshot = None
    if rebind:
        website = WebsiteInput(work_id=data.work_id, library_id=data.library_id, season=data.season, **data.binding)
        snapshot = await website_snapshot(website)
        if snapshot.get("unconfirmed"):
            raise ValueError("无法建立追踪起点，请先修正集数映射")
    with session(immediate=True) as db:
        item = get(db, Subscription, identity)
        if data.kind == "kazumi" and data.enabled:
            active = db.scalars(select(Subscription).where(Subscription.kind == "kazumi",
                Subscription.work_id == data.work_id, Subscription.season == data.season,
                Subscription.enabled.is_(True), Subscription.id != identity))
            if any(source_key(s.binding.get("rule_id"), s.binding.get("source", "")) ==
                    source_key(data.binding.get("rule_id"), data.binding.get("source", "")) for s in active):
                raise ValueError("该来源已在追番，请编辑现有设置")
        for key, value in data.model_dump().items():
            setattr(item, key, value)
        if item.kind == "kazumi":
            item.downloader_id = None
            if item.enabled:
                set_setting(db, "subscription_completed:" + item.id, {"completed": False})
        if snapshot:
            if item.id:
                set_setting(db, "backup_source:" + item.id, {})
            item.binding = binding_from(website, snapshot)
            item.baseline = max((e["episode"] for e in snapshot["entries"] if e.get("episode") is not None and e["state"] != "unmapped"), default=0)
            set_setting(db, "tracking:" + item.id, {"latest": item.baseline})
        if item.kind == "kazumi":
            website = WebsiteInput(work_id=item.work_id, library_id=item.library_id, season=item.season, **item.binding)
            validate_target(db, website)
            save_website_source(db, website)
        if schedule_changed or (snapshot and item.enabled):
            item.next_check = next_due(item)
        return row(item)


@router.post("/subscriptions/{identity}/cancel")
def cancel_subscription(identity: str):
    with session() as db:
        item = get(db, Subscription, identity)
        item.enabled, item.next_check, item.last_result = False, None, "已取消追番"
        key = "subscription_completed:" + item.id
        set_setting(db, key, {**get_setting(db, key), "cancelled": True})
        return {"ok": True}


@router.get("/subscriptions/defaults")
def subscription_defaults():
    return {"timezone": os.getenv("TZ") or "Asia/Hong_Kong", "schedule_kind": "daily"}


@router.post("/subscriptions/{identity}/check")
def check_subscription(identity: str):
    with session() as db:
        get(db, Subscription, identity)
        return row(enqueue(db, "subscription", {"subscription_id": identity}))


@router.get("/subscriptions/{identity}/preview")
async def preview_subscription_route(identity: str):
    from .websites import availability, website_snapshot
    with session() as db:
        item = get(db, Subscription, identity)
        if item.kind == "rss":
            return preview_subscription(db, item)
        data = WebsiteInput(work_id=item.work_id, library_id=item.library_id, season=item.season, **item.binding)
    snapshot = await website_snapshot(data)
    with session() as db:
        return [{**entry, "accepted": entry["state"] == "missing" and item.baseline is not None and entry["episode"] > item.baseline,
            "reason": entry["reason"] or ("追踪起点之前，请使用补全" if item.baseline is None or entry["episode"] <= item.baseline else "等待检查更新")}
            for entry in availability(db, data, snapshot["entries"])]
