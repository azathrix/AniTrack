import asyncio
import logging
from concurrent.futures import Future
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from threading import Thread

import httpx

from sqlalchemy import delete, or_, select

from .db import get_setting, session, set_setting
from .download_control import builtin
from .download_retry import RetryLater, options
from .models import DownloadTask, ExternalIdentity, Feed, Job, Library, Setting, Subscription, TorrentPreview, now

logger = logging.getLogger("anitrick.jobs")

# Long transfers must not occupy the slots used by search or downloader control.
JOB_LANES = {"download": "transfer", "upscale": "upscale", "resource_search": "search",
    "sync_downloads": "sync", "scan": "files", "organize": "files", "archive": "files"}
LANE_LIMITS = {"transfer": 2, "upscale": 1, "files": 1, "search": 1, "sync": 1, "maintenance": 2}


@asynccontextmanager
async def background_service():
    """Keep synchronous filesystem/SQLite waits off the HTTP event loop."""
    ready, finished = Future(), Future()

    async def serve():
        from .maintenance import maintenance_loop
        tasks = [asyncio.create_task(worker()), asyncio.create_task(maintenance_loop())]
        ready.set_result((asyncio.get_running_loop(), asyncio.current_task()))
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def run():
        try:
            asyncio.run(serve())
        except asyncio.CancelledError:
            finished.set_result(None)
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(exc)
            finished.set_exception(exc)
            logger.exception("后台任务服务意外停止")
        else:
            finished.set_result(None)

    thread = Thread(target=run, name="anitrick-jobs")
    thread.start()
    try:
        await asyncio.shield(asyncio.wrap_future(ready))
        yield
    finally:
        if not ready.done():
            await asyncio.shield(asyncio.wrap_future(ready))
        if not ready.exception() and not finished.done():
            loop, task = ready.result()
            if not loop.is_closed():
                loop.call_soon_threadsafe(task.cancel)
        # Join only after download cancellation has flushed resumable checkpoints.
        await asyncio.to_thread(thread.join)
        finished.result()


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
        if job.state not in {"queued", "running"}:
            return
        if job.kind == "download":
            task = db.get(DownloadTask, job.payload["task_id"])
            if task.state in {"pausing", "paused", "cancelled"}:
                task.state = "cancelled" if task.state == "cancelled" else "paused"
                job.state, job.message = task.state, "已取消" if task.state == "cancelled" else "已暂停"
                return
        job.state, job.attempts, job.updated_at = "running", job.attempts + 1, now()
        kind, payload = job.kind, job.payload
        if kind == "download" and task.details.get("retry_at"):
            task.details = {**task.details, "retry_at": None, "phase": "正在重连"}
            job.payload = {k: v for k, v in payload.items() if k != "retry_at"}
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
            previous_progress = job.progress
            job.state, job.progress, job.result, job.message, job.updated_at = "completed", 1, result or {}, "执行完成", now()
            if kind == "download" and ((result or {}).get("paused") or (result or {}).get("cancelled")):
                task = db.get(DownloadTask, payload["task_id"])
                task.state = "cancelled" if task.state == "cancelled" else "paused"
                task.speed, task.eta = 0, None
                job.state, job.progress, job.message = task.state, previous_progress, "已取消" if task.state == "cancelled" else "已暂停"
            if kind == "upscale" and (result or {}).get("cancelled"):
                job.state, job.message = "cancelled", "已取消，原文件保留"
    except asyncio.CancelledError:
        with session() as db:
            job = db.get(Job, identity)
            # Leave external submissions marked running so startup reconciles an unknown outcome.
            job.state = "running" if kind == "download" else "queued"
            job.message = "服务停止，启动后核对执行状态"
            if kind == "download":
                task = db.get(DownloadTask, payload["task_id"])
                if task.state in {"paused", "pausing", "cancelled"}:
                    task.state = "cancelled" if task.state == "cancelled" else "paused"
                    job.state = task.state
                task.speed, task.eta = 0, None
        raise
    except RetryLater as exc:
        with session(immediate=True) as db:
            job = db.get(Job, identity)
            task = db.get(DownloadTask, payload["task_id"])
            if task.state in {"cancelled", "pausing", "paused"}:
                job.state = task.state = "cancelled" if task.state == "cancelled" else "paused"
            else:
                due = (datetime.now(timezone.utc) + timedelta(seconds=exc.seconds)).isoformat()
                job.state, job.updated_at, job.message = "queued", now(), str(exc)
                job.payload = {**job.payload, "retry_at": due}
                task.state, task.error = "queued", ""
                task.details = {**task.details, "retry_at": due, "phase": str(exc),
                    "cooldowns": exc.cooldowns + 1}
            task.speed, task.eta = 0, None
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
                if task.state in {"pausing", "paused", "cancelled"}:
                    task.state = "cancelled" if task.state == "cancelled" else "paused"
                    job.state, job.message = task.state, "已取消" if task.state == "cancelled" else "已暂停"
                else:
                    task.state, task.error = "failed", str(exc)
                    task.episode_key = None
                task.speed, task.eta = 0, None
            if kind == "archive":
                task = db.get(DownloadTask, payload["task_id"])
                task.state, task.error = "awaiting_approval", str(exc)
            if kind == "subscription":
                db.get(Subscription, payload["subscription_id"]).last_result = str(exc)
                key = "tracking:" + payload["subscription_id"]
                set_setting(db, key, {**get_setting(db, key), "error": str(exc)})
            if kind == "refresh_metadata":
                key = "metadata_refresh:" + payload["work_id"]
                set_setting(db, key, {**get_setting(db, key), "error": str(exc)})
            if kind == "feed":
                db.get(Feed, payload["feed_id"]).error = str(exc)
        logger.warning("Task %s (%s) failed: %s", identity, kind, type(exc).__name__)


def recover_download_jobs():
    with session() as db:
        for job in db.scalars(select(Job).where(Job.state == "running")):
            task = db.get(DownloadTask, job.payload.get("task_id")) if job.kind == "download" else None
            if task and task.state in {"pausing", "paused", "cancelled"}:
                task.state = "cancelled" if task.state == "cancelled" else "paused"
                task.speed, task.eta = 0, None
                job.state = task.state
            elif task and (task.state == "archived" or task.details.get("file_ids") or (task.progress >= 1 and not task.library_id)):
                job.state, job.progress, job.message = "completed", 1, "下载已完成"
            elif task and not builtin(task):
                job.state = "failed"
                job.message = "提交下载时服务中断，请先核对下载器；已有任务可在全部任务中接管，避免重复提交"
                task.state, task.error = "failed", job.message
                task.episode_key = None
            else:
                job.state = "queued"
                if task:
                    task.state, task.speed, task.eta = "queued", 0, None


async def worker():
    active = {}
    cleanup_task = None
    recover_download_jobs()
    tick = 0
    try:
        while True:
            active = {task: kind for task, kind in active.items() if not task.done()}
            if tick % 5 == 0:
                download_limit = options().downloads
            for lane, limit in LANE_LIMITS.items():
                if lane == "transfer":
                    limit = download_limit
                available = limit - sum(value == lane for value in active.values())
                kinds = [kind for kind, value in JOB_LANES.items() if value == lane]
                for _ in range(available):
                    with session() as db:
                        query = select(Job).where(Job.state == "queued").order_by(Job.created_at, Job.id)
                        query = query.where(Job.kind.in_(kinds) if kinds else Job.kind.not_in(JOB_LANES))
                        query = query.where(or_(Job.kind.not_in(["upscale", "download"]), Job.payload["retry_at"].as_string().is_(None),
                            Job.payload["retry_at"].as_string() <= now()))
                        if lane == "upscale":
                            query = query.order_by(None).order_by(Job.payload["priority"].as_string().desc(), Job.created_at, Job.id)
                        job = db.scalar(query.limit(1))
                        if not job:
                            break
                        identity = job.id
                        job.state = "running"
                    active[asyncio.create_task(run_job(identity))] = lane
            if tick % 30 == 0:
                schedule()
                if cleanup_task is None or cleanup_task.done():
                    from .upscale import reconcile_remote_tasks
                    # Cleanup has its own lane: an offline node cannot block regular jobs.
                    if cleanup_task is not None:
                        try:
                            cleanup_task.result()
                        except Exception:
                            logger.exception("超分节点清理失败，将在下次继续")
                    cleanup_task = asyncio.create_task(reconcile_remote_tasks())
            tick += 1
            await asyncio.sleep(1)
    finally:
        if cleanup_task is not None:
            cleanup_task.cancel()
            await asyncio.gather(cleanup_task, return_exceptions=True)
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
            ExternalIdentity.scope.in_(["work", "season"]), ExternalIdentity.provider.in_(["tmdb", "bangumi"])))}
        settings = dict(db.execute(select(Setting.key, Setting.value).where(
            Setting.key.startswith("airing:") | Setting.key.startswith("metadata_refresh:"))).all())
        for work_id in metadata_works:
            if overdue(settings.get("metadata_refresh:" + work_id, {}).get("checked_at"),
                    60 if not settings.get("airing:" + work_id) else 1440):
                enqueue(db, "refresh_metadata", {"work_id": work_id})
        for feed in db.scalars(select(Feed).where(Feed.enabled.is_(True))):
            if overdue(feed.last_checked, 30):
                enqueue(db, "feed", {"feed_id": feed.id})
        # Only retry non-destructive network reads automatically. Mutations require explicit retry.
        for job in db.scalars(select(Job).where(Job.state == "failed", Job.attempts < 3, Job.kind.in_(["feed"]))):
            if overdue(job.updated_at, 2 ** job.attempts):
                job.state = "queued"
