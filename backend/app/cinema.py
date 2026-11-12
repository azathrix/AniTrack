"""Bounded, short-lived catalogue reads shared by progressive page requests."""
import asyncio
from threading import Lock
from time import monotonic

from sqlalchemy import event

from . import db
from .models import ExternalIdentity, Rule, Setting, Work
from .vod import browse_cinema


class CinemaPages:
    def __init__(self):
        self.pages = {}
        self.slots = asyncio.Semaphore(4)
        self.revision = 0
        self.lock = Lock()
        self.factory = db.SessionLocal
        self.listeners = []
        changed_key = ("cinema_changed", id(self))

        def flushed(session, _):
            if any(isinstance(item, (Rule, Work, ExternalIdentity)) or
                   (isinstance(item, Setting) and (item.key in {"providers", "network"} or
                    item.key.startswith(("website_bindings:", "website_sources:")))) for item in session.new | session.dirty | session.deleted):
                session.info[changed_key] = True

        def committed(session):
            if session.info.pop(changed_key, False):
                with self.lock:
                    self.revision += 1

        def rolled_back(session):
            session.info.pop(changed_key, None)

        for name, listener in [("after_flush", flushed), ("after_commit", committed), ("after_rollback", rolled_back)]:
            event.listen(self.factory, name, listener)
            self.listeners.append((name, listener))

    async def get(self, page, kind, catalog, refresh):
        with self.lock:
            revision = self.revision
        key = (page, kind, catalog, refresh)
        previous = None
        current = self.pages.get(key)
        # Let an in-flight page finish even when a scan updates metadata.
        # Restarting it on every commit can starve all source results.
        if current and current["task"].done() and current["revision"] != revision:
            previous = self.pages.pop(key)["value"]
        for old_key, entry in list(self.pages.items()):
            if entry["task"].done() and monotonic() - entry["created"] > 300:
                del self.pages[old_key]
        if key not in self.pages:
            if len(self.pages) >= 128:
                oldest = next((k for k, entry in self.pages.items() if entry["task"].done()), None)
                if oldest is None:
                    raise ValueError("来源仍在加载，请稍后重试")
                del self.pages[oldest]
            entry = {"created": monotonic(), "revision": revision, "value": previous or {
                "items": [], "has_more": False, "errors": [], "catalog": catalog}}

            def publish(value):
                entry["value"] = value

            async def load():
                try:
                    publish(await browse_cinema(page, kind, catalog, publish=publish, limit=self.slots))
                except Exception as exc:
                    entry["error"] = exc

            entry["task"] = asyncio.create_task(load())
            self.pages[key] = entry
        entry = self.pages[key]
        # Fast sources usually finish in one round trip. Slow sources continue
        # independently and publish into the next poll without holding HTTP open.
        await asyncio.wait({entry["task"]}, timeout=0.15)
        if "error" in entry:
            self.pages.pop(key, None)
            raise entry["error"]
        return {**entry["value"], "loading": not entry["task"].done()}

    async def close(self):
        tasks = [entry["task"] for entry in self.pages.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.pages.clear()
        for name, listener in self.listeners:
            event.remove(self.factory, name, listener)
        self.listeners.clear()
