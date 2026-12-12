"""Bound retention for disposable jobs, never for media or recovery records."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from .db import session
from .models import Job, Session, Setting
from .paths import checked_path, digest

logger = logging.getLogger("anitrick.maintenance")


def prune_history(at=None):
    at = at or datetime.now(timezone.utc)
    removed = 0
    # Keep actionable failures and every download/organize/archive/upscale job.
    # Previews expire at 24 hours; give them another day before removal.
    policies = [("sync_downloads", 7), ("resource_search", 7), ("completion_preview", 2)]
    with session() as db:
        for kind, days in policies:
            ids = select(Job.id).where(Job.kind == kind, Job.state == "completed",
                Job.updated_at < (at - timedelta(days=days)).isoformat()).order_by(Job.updated_at).limit(5000)
            removed += db.execute(delete(Job).where(Job.id.in_(ids))).rowcount
        db.execute(delete(Session).where(Session.expires_at < at.isoformat()))
    with session() as db:
        for setting in db.scalars(select(Setting).where(Setting.key.startswith("original:"))):
            value = setting.value
            if value["expires"] > at.isoformat():
                continue
            job = db.get(Job, setting.key.split(":")[1])
            if not job or job.state != "completed":
                continue
            path = checked_path(value["path"])
            if not checked_path(job.payload["path"]).is_file():
                continue
            if path.exists():
                if path.name != f".{job.id}.original{path.suffix}" or digest(path) != value["sha256"]:
                    continue
                path.unlink()
            db.delete(setting)
    return removed


async def maintenance_loop():
    while True:
        try:
            await asyncio.to_thread(prune_history)
        except Exception:
            logger.exception("临时记录清理失败，下次重试")
        await asyncio.sleep(3600)
