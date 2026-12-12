"""Persistent download controls; stopping an attempt releases its worker slot."""
import asyncio
from contextlib import suppress
from urllib.parse import urlsplit

from sqlalchemy import select

from .db import session
from .models import DownloadTask, Job, now


def builtin(task):
    return bool(task.details.get("builtin") or task.details.get("engine") in {"http", "ffmpeg"}
        or task.details.get("resource_type") == "hls" or urlsplit(task.uri).path.lower().endswith(".m3u8"))


def actions(task):
    if task.cleaned_at:
        return []
    result = []
    if task.state in {"failed", "cancelled"}:
        result.append("retry")
    if task.progress < 1:
        if task.state in {"queued", "resolving", "downloading", "seeding"}:
            result.append("pause")
        if task.state == "paused":
            result.append("resume")
        if task.state in {"queued", "resolving", "downloading", "seeding", "pausing", "paused", "failed"}:
            result.append("cancel")
    if task.state in {"archived", "failed", "cancelled"} or (task.state == "completed" and not task.library_id):
        result.append("cleanup")
    return result


def jobs_for(db, task_id):
    return list(db.scalars(select(Job).where(Job.kind == "download",
        Job.payload["task_id"].as_string() == task_id).order_by(Job.created_at.desc())))


def stop_state(task_id):
    with session() as db:
        task = db.get(DownloadTask, task_id)
        return task.state if task.state in {"pausing", "paused", "cancelled"} else None


def stopped(task_id):
    with session(immediate=True) as db:
        task = db.get(DownloadTask, task_id)
        state = "cancelled" if task.state == "cancelled" else "paused"
        task.state, task.speed, task.eta = state, 0, None
        task.details = {**task.details, "phase": "已取消" if state == "cancelled" else "已暂停"}
        return {state: True}


async def controlled(task_id, operation):
    if stop_state(task_id):
        return stopped(task_id)
    attempt = asyncio.create_task(operation())
    try:
        while not attempt.done():
            await asyncio.wait({attempt}, timeout=0.2)
            if stop_state(task_id):
                attempt.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await attempt
                return stopped(task_id)
        return await attempt
    finally:
        if not attempt.done():
            attempt.cancel()
            with suppress(asyncio.CancelledError):
                await attempt


def local_action(db, task, action):
    """Called only for built-in transfers or not-yet-submitted external jobs."""
    jobs = jobs_for(db, task.id)
    running = any(job.state == "running" for job in jobs)
    if task.details.get("retry_at"):
        task.details = {**task.details, "retry_at": None}
        for job in jobs:
            if job.state == "queued":
                job.payload = {**job.payload, "retry_at": None}
    if action == "pause":
        task.state = "pausing" if running else "paused"
        task.speed, task.eta = 0, None
        task.details = {**task.details, "phase": "暂停中" if running else "已暂停"}
        for job in jobs:
            if job.state == "queued":
                job.state, job.message, job.updated_at = "paused", "已暂停", now()
    elif action == "resume":
        if running:
            raise ValueError("正在暂停，请稍后继续")
        task.state, task.error = "queued", ""
        task.details = {**task.details, "phase": "排队中"}
        job = next((job for job in jobs if job.state == "paused"), None)
        if job:
            job.state, job.message, job.updated_at = "queued", "等待继续", now()
        else:
            db.add(Job(kind="download", payload={"task_id": task.id}))
    elif action == "cancel":
        task.state, task.episode_key, task.speed = "cancelled", None, 0
        for job in jobs:
            if job.state in {"queued", "paused"}:
                job.state, job.message, job.updated_at = "cancelled", "已取消", now()
