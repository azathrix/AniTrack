"""Progressive all-source search backed by the persistent job result."""
import asyncio

import httpx

from sqlalchemy import select

from .db import session
from .models import Feed, Job, Resource, Rule
from .resources import resource_provider


def search_groups(db, scope="all"):
    return [{"id": "rule:" + r.id, "rule_id": r.id, "kind": r.document.get("provider", "kazumi"), "name": r.name,
             "state": "queued", "items": [], "error": ""} for r in db.scalars(select(Rule).where(Rule.enabled.is_(True)))
             if scope != "vod" or r.document.get("provider") == "maccms"] + ([
        {"id": "rss:" + f.id, "feed_id": f.id, "kind": "rss", "name": f.name,
         "state": "queued", "items": [], "error": ""} for f in db.scalars(select(Feed).where(Feed.enabled.is_(True)))] if scope == "all" else [])


async def run_search(identity):
    with session() as db:
        job = db.get(Job, identity)
        query = job.payload["q"]
        groups = job.result.get("groups", [])
    limit = asyncio.Semaphore(4)

    async def search_group(group):
        if group["state"] == "completed":
            return
        async with limit:
            try:
                with session() as db:
                    if group["kind"] == "rss":
                        items = [{"title": r.title, "uri": r.uri, "parsed": r.parsed, "poster": "", "id": r.id}
                            for r in db.scalars(select(Resource).where(Resource.feed_id == group["feed_id"],
                                Resource.title.icontains(query, autoescape=True)).limit(100))]
                    else:
                        rule = db.get(Rule, group["rule_id"])
                        if not rule or not rule.enabled:
                            raise ValueError("来源已停用")
                if group["kind"] != "rss":
                    items = await asyncio.wait_for(resource_provider(rule.document).search(query), timeout=20)
                group.update(state="completed", items=items[:100], error="")
            except Exception as exc:
                error = "来源搜索超时" if isinstance(exc, (TimeoutError, httpx.TimeoutException)) else str(exc)
                if isinstance(exc, httpx.HTTPStatusError):
                    error = f"来源返回 HTTP {exc.response.status_code}，请稍后重试或检查规则"
                elif isinstance(exc, httpx.RequestError):
                    error = "无法连接来源，请检查网络或代理后重试"
                group.update(state="failed", error=error, items=[])
            with session() as db:
                job = db.get(Job, identity)
                job.result = {"groups": groups, "q": query}
                job.progress = sum(g["state"] in {"completed", "failed"} for g in groups) / max(len(groups), 1)
    await asyncio.gather(*(search_group(group) for group in groups))
    return {"q": query, "groups": groups}
