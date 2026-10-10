import asyncio
import logging
from datetime import datetime, timedelta, timezone

import httpx

from sqlalchemy import delete, or_, select

from .db import get_setting, session, set_setting
from .models import DownloadTask, ExternalIdentity, Feed, Job, Library, Subscription, TorrentPreview, now

logger = logging.getLogger("anitrick.jobs")


def enqueue(db, kind, payload):
    for existing in db.scalars(select(Job).where(Job.kind == kind, Job.state.in_(["queued", "running"]))):
        if existing.payload == payload:
            return existing
    job = Job(kind=kind, payload=payload)
    db.add(job)
    db.flush()
    return job


def progress(identity, amount, message):
    with session() as db:
        job = db.get(Job, identity)
        job.progress, job.message, job.updated_at = amount, message, now()


async def run_job(identity):
    from .upscale import process as upscale
    from .search import run_search
    from .websites import advance_schedule, refresh_pending_metadata
    from .media import scan_library
    from .organizer import execute_plan
    from .resources import refresh_feed
    from .subscriptions import check_subscription
    from .transfers import archive_download, dispatch_download, sync_downloads, organize_downloads
    with session() as db:
        job = db.get(Job, identity)
        job.state, job.attempts, job.updated_at = "running", job.attempts + 1, now()
        kind, payload = job.kind, job.payload
        # Persist attempt time even on network failure to prevent a 30-second retry loop.
        if kind == "scan" and (item := db.get(Library, payload["library_id"])):
            item.last_scan = now()
        if kind == "subscription" and (item := db.get(Subscription, payload["subscription_id"])):
            item.last_checked = now()
            advance_schedule(item)
        if kind == "feed" and (item := db.get(Feed, payload["feed_id"])):
            item.last_checked = now()
        if kind == "refresh_metadata":
            key = "metadata_refresh:" + payload["work_id"]
            set_setting(db, key, {**get_setting(db, key), "checked_at": now()})
    def report(amount, message):
        progress(identity, amount, message)
    try:
        handlers = {
            "scan": lambda: scan_library(payload["library_id"], report),
            "organize": lambda: organize_downloads(payload["plan_id"], payload["download_ids"], report) if payload.get("download_ids") else execute_plan(payload["plan_id"], report),
            "download": lambda: dispatch_download(payload["task_id"], report),
            "archive": lambda: archive_download(payload["task_id"], payload["plan_id"], report),
            "feed": lambda: refresh_feed(payload["feed_id"]),
            "subscription": lambda: check_subscription(payload["subscription_id"], report),
            "sync_downloads": lambda: sync_downloads(report),
            "resource_search": lambda: run_search(identity),
            "refresh_metadata": lambda: refresh_pending_metadata(payload["work_id"]),
            "upscale": lambda: upscale(identity, report),
        }
        if kind not in handlers:
            raise ValueError("未知的任务类型")
        result = await handlers[kind]()
        with session() as db:
            job = db.get(Job, identity)
            job.state, job.progress, job.result, job.message, job.updated_at = "completed", 1, result or {}, "执行完成", now()
            if kind == "upscale" and (result or {}).get("cancelled"):
                job.state, job.message = "cancelled", "已取消，原文件保留"
    except asyncio.CancelledError:
        with session() as db:
            job = db.get(Job, identity)
            # Leave external submissions marked running so startup reconciles an unknown outcome.
            job.state = "running" if kind == "download" else "queued"
            job.message = "服务停止，启动后核对执行状态"
        raise
    except Exception as exc:
        with session() as db:
            job = db.get(Job, identity)
            job.state, job.message, job.updated_at = "failed", str(exc), now()
            if kind == "upscale" and job.payload.get("cancel_requested"):
                job.state, job.message = "cancelled", "已取消，原文件保留"
            elif kind == "upscale" and isinstance(exc, httpx.TransportError):
                delay = min(15, 2 ** min(job.attempts, 4))
                job.state, job.message = "queued", f"台式机连接中断，{delay} 分钟后自动重连；原片保留"
                job.payload = {**job.payload, "retry_at": (datetime.now(timezone.utc) + timedelta(minutes=delay)).isoformat()}
            if kind == "download":
                task = db.get(DownloadTask, payload["task_id"])
                if task.state != "cancelled":
                    task.state, task.error = "failed", str(exc)
                task.episode_key = None
            if kind == "archive":
                task = db.get(DownloadTask, payload["task_id"])
                task.state, task.error = "awaiting_approval", str(exc)
            if kind == "subscription":
                db.get(Subscription, payload["subscription_id"]).last_result = str(exc)
            if kind == "refresh_metadata":
                key = "metadata_refresh:" + payload["work_id"]
                set_setting(db, key, {**get_setting(db, key), "error": str(exc)})
            if kind == "feed":
                db.get(Feed, payload["feed_id"]).error = str(exc)
        logger.warning("Task %s (%s) failed: %s", identity, kind, type(exc).__name__)


async def worker():
    active = {}
    with session() as db:
        for job in db.scalars(select(Job).where(Job.state == "running")):
            task = db.get(DownloadTask, job.payload.get("task_id")) if job.kind == "download" else None
            if task and not task.details.get("builtin") and task.details.get("engine") not in {"ffmpeg", "http"}:
                job.state = "failed"
                job.message = "提交下载时服务中断，请先核对下载器；已有任务可在全部任务中接管，避免重复提交"
                task.state, task.error = "failed", job.message
                task.episode_key = None
            else:
                job.state = "queued"
    tick = 0
    try:
        while True:
            active = {task: kind for task, kind in active.items() if not task.done()}
            if len(active) < 3:
                with session() as db:
                    query = select(Job).where(Job.state == "queued").order_by(Job.created_at)
                    query = query.where(or_(Job.kind != "upscale", Job.payload["retry_at"].as_string().is_(None),
                        Job.payload["retry_at"].as_string() <= now()))
                    if any(kind in {"organize", "archive"} for kind in active.values()):
                        query = query.where(Job.kind.not_in(["organize", "archive"]))
                    if sum(kind == "download" for kind in active.values()) >= 2:
                        query = query.where(Job.kind != "download")
                    if "scan" in active.values():
                        query = query.where(Job.kind != "scan")
                    if "upscale" in active.values():
                        query = query.where(Job.kind != "upscale")
                    job = db.scalar(query)
                    if job:
                        identity = job.id
                        kind = job.kind
                        job.state = "running"
                    else:
                        identity = None
                if identity:
                    active[asyncio.create_task(run_job(identity))] = kind
            if tick % 30 == 0:
                schedule()
            tick += 1
            await asyncio.sleep(1)
    finally:
        for task in active:
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)


def schedule():
    def overdue(value, minutes):
        return not value or (datetime.now(timezone.utc) - datetime.fromisoformat(value)).total_seconds() > minutes * 60
    with session() as db:
        enqueue(db, "sync_downloads", {})
        for library in db.scalars(select(Library)):
            if overdue(library.last_scan, library.scan_minutes):
                enqueue(db, "scan", {"library_id": library.id})
        for subscription in db.scalars(select(Subscription).where(Subscription.enabled.is_(True))):
            if (subscription.next_check and datetime.fromisoformat(subscription.next_check) <= datetime.now(timezone.utc)) or (
                    not subscription.next_check and overdue(subscription.last_checked, subscription.interval_minutes)):
                enqueue(db, "subscription", {"subscription_id": subscription.id})
        db.execute(delete(TorrentPreview).where(TorrentPreview.expires_at < now()))
        metadata_works = {e.work_id for e in db.scalars(select(ExternalIdentity).where(
            ExternalIdentity.scope == "work", ExternalIdentity.provider.in_(["tmdb", "bangumi"])))}
        for work_id in metadata_works:
            if overdue(get_setting(db, "metadata_refresh:" + work_id).get("checked_at"),
                    60 if not get_setting(db, "airing:" + work_id) else 1440):
                enqueue(db, "refresh_metadata", {"work_id": work_id})
        for feed in db.scalars(select(Feed).where(Feed.enabled.is_(True))):
            if overdue(feed.last_checked, 30):
                enqueue(db, "feed", {"feed_id": feed.id})
        # Only retry non-destructive network reads automatically. Mutations require explicit retry.
        for job in db.scalars(select(Job).where(Job.state == "failed", Job.attempts < 3, Job.kind.in_(["feed"]))):
            if overdue(job.updated_at, 2 ** job.attempts):
                job.state = "queued"
