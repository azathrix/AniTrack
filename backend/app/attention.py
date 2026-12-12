"""Actionable items and season diagnostics, fetched only on demand."""
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy import func, select

from .db import get_setting, session, set_setting
from .media import episode_status
from .models import DownloadTask, Job, MediaFile, Setting, Subscription, Work
from .organizer import artwork
from .paths import checked_path
from .review import file_views
from .schemas import WebsiteInput
from .security import require_admin
from .websites import alternatives, binding_from, website_snapshot

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_admin)])


@router.get("/subscriptions/{identity}/diagnostics")
def diagnostics(identity: str):
    with session() as db:
        sub = db.get(Subscription, identity)
        if not sub:
            raise ValueError("追番不存在")
        choices = alternatives(db, sub)
        backup = get_setting(db, "backup_source:" + identity)
        episodes = [e for e in episode_status(db, sub.work_id) if e["season"] == sub.season]
        failed = {n: tid for n, tid in db.execute(select(DownloadTask.episode, DownloadTask.id).where(
            DownloadTask.work_id == sub.work_id, DownloadTask.season == sub.season,
            DownloadTask.state == "failed", DownloadTask.cleaned_at.is_(None)).order_by(DownloadTask.created_at))}
        for e in episodes:
            if e["state"] != "collected" and not e["download_id"] and e["number"] in failed:
                e.update(task_state="failed", download_id=failed[e["number"]])
        return {"choices": choices, "backup": next((i for i, x in enumerate(choices)
                if x == backup.get("source") and backup.get("primary") == sub.binding), -1),
                "episodes": [e for e in episodes if e["state"] == "missing" or e["download_id"]]}


@router.put("/subscriptions/{identity}/backup")
async def backup_source(identity: str, data: WebsiteInput | None = None):
    with session() as db:
        sub = db.get(Subscription, identity)
        if not sub or sub.kind != "kazumi":
            raise ValueError("网站追番不存在")
        if not data:
            set_setting(db, "backup_source:" + identity, {})
            return {"ok": True}
        if data.model_dump() not in alternatives(db, sub):
            raise ValueError("请先在来源管理绑定同季来源")
    snapshot = await website_snapshot(data)
    anchors = binding_from(data, snapshot)["anchors"]
    if not anchors or snapshot.get("unconfirmed"):
        raise ValueError("备用线路无法确认集号")
    with session(immediate=True) as db:
        current = db.get(Subscription, identity)
        if current.binding != sub.binding or data.model_dump() not in alternatives(db, current):
            raise ValueError("追番配置已变化")
        set_setting(db, "backup_source:" + identity, {"source": data.model_dump(), "anchors": anchors, "primary": sub.binding})
    return {"ok": True}


@router.get("/recent")
def recent():
    with session() as db:
        return [{"id": wid, "title": title} for wid, title in db.execute(select(Work.id, Work.title)
                .join(MediaFile, MediaFile.work_id == Work.id).where(MediaFile.state.in_(["matched", "organized"]))
                .group_by(Work.id).order_by(func.max(MediaFile.created_at).desc()).limit(5))]


@router.get("/attention")
def attention():
    rows = []
    with session() as db:
        for t in db.scalars(select(DownloadTask).where(DownloadTask.cleaned_at.is_(None),
                DownloadTask.state.in_(["failed", "awaiting_path", "awaiting_approval"]))):
            rows.append(("下载", t.title, t.error or ("等待确认" if t.state == "awaiting_approval" else "目录待配置"),
                         "/downloads?task=" + t.id, ""))
        for f in file_views(db, compact=True):
            if f["needs_attention"] and f["attention_state"] in {"conflict", "failed", "missing", "unmatched", "unmapped"}:
                rows.append(("整理", Path(f["path"]).name, f["attention_reason"], "/organize?file=" + f["id"], ""))
        for key, value in db.execute(select(Setting.key, Setting.value).where(
                Setting.key.startswith("artwork:") | Setting.key.startswith("tracking:"))):
            identity = key.split(":", 1)[1]
            if key.startswith("artwork:") and value:
                rows.append(("整理", Path(next(iter(value))).parent.name, "图片待补齐", "", identity))
            elif value.get("error"):
                sub = db.get(Subscription, identity)
                if sub and sub.enabled:
                    rows.append(("追番", db.get(Work, sub.work_id).title, value["error"], "/subscriptions?subscription=" + sub.id + ("&kind=rss" if sub.kind == "rss" else ""), ""))
        for j in db.scalars(select(Job).where(Job.kind == "upscale", Job.state.in_(["queued", "failed"]))):
            if not j.payload.get("hidden") and (j.state == "failed" or j.payload.get("retry_at")):
                rows.append(("超分", Path(j.payload["path"]).name, j.message, "/upscale?task=" + j.id, ""))
    return [dict(kind=k, title=t, reason=r, link=link, retry=i) for k, t, r, link, i in rows]


@router.post("/artwork/{identity}/retry")
async def retry_artwork(identity: str):
    key = "artwork:" + identity
    with session() as db:
        pending = get_setting(db, key)
    for destination, item in pending.items():
        await artwork(item["url"], checked_path(destination))
    with session() as db:
        set_setting(db, key, {})
    return {"ok": True}
