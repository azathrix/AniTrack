"""Build the manual-review queue independently from the media catalogue."""
from pathlib import Path
from threading import Lock

from sqlalchemy import event, inspect, select
from sqlalchemy.orm import defer, load_only

from .models import DownloadTask, Job, Library, MediaFile, OrganizationPlan, Work
from .organization_history import plan_jobs


def configure_count_cache(factory):
    # Shared only by sessions of this database/process. Failed transactions
    # never publish counts; progress-only writes do not invalidate the badge.
    cache = {"revision": 0, "value": None, "lock": Lock()}
    factory.configure(info={"review_count": cache})
    fields = {Work: ("confirmed", "kind"), Library: ("kind",),
        MediaFile: ("work_id", "library_id", "state", "error", "season", "episode"),
        DownloadTask: ("state", "error", "details"), OrganizationPlan: ("state", "entries", "created_at"),
        Job: ("state", "kind", "payload", "created_at")}

    def relevant(item):
        return type(item) in fields and (not isinstance(item, Job) or item.kind in {"organize", "archive"})

    def changed(item, key):
        history = inspect(item).attrs[key].history
        if not history.has_changes():
            return False
        if isinstance(item, DownloadTask) and key == "details" and history.deleted:
            return history.deleted[0].get("file_ids", []) != item.details.get("file_ids", [])
        if isinstance(item, OrganizationPlan) and key == "entries" and history.deleted:
            return [(e["file_id"], e.get("status")) for e in history.deleted[0]] != [
                (e["file_id"], e.get("status")) for e in item.entries]
        return True

    @event.listens_for(factory, "after_flush")
    def flushed(db, _):
        if any(relevant(item) for item in db.new | db.deleted) or any(
                relevant(item) and any(changed(item, key) for key in fields[type(item)]) for item in db.dirty):
            db.info["review_changed"] = True

    @event.listens_for(factory, "do_orm_execute")
    def bulk_write(state):
        if (state.is_update or state.is_delete or state.is_insert) and state.bind_mapper and state.bind_mapper.class_ in fields:
            state.session.info["review_changed"] = True

    @event.listens_for(factory, "after_commit")
    def committed(db):
        if db.info.pop("review_changed", False):
            with cache["lock"]:
                cache["revision"] += 1
                cache["value"] = None

    @event.listens_for(factory, "after_rollback")
    def rolled_back(db):
        db.info.pop("review_changed", None)


def count_pending(db):
    db.flush()
    cache = db.info.get("review_count")
    if not cache or db.info.get("review_changed"):
        return file_views(db, count_only=True)
    with cache["lock"]:
        revision, value = cache["revision"], cache["value"]
    if value is not None:
        return value
    value = file_views(db, count_only=True)
    with cache["lock"]:
        if revision == cache["revision"]:
            cache["value"] = value
    return value


def file_views(db, *, count_only=False, compact=False):
    works_query, libraries_query, files_query = select(Work), select(Library), select(MediaFile)
    if compact:
        files_query = files_query.options(defer(MediaFile.media_info))
    if count_only:
        works_query = works_query.options(load_only(Work.id, Work.kind, Work.confirmed))
        libraries_query = libraries_query.options(load_only(Library.id, Library.kind))
        files_query = files_query.options(load_only(MediaFile.id, MediaFile.work_id, MediaFile.library_id,
            MediaFile.state, MediaFile.error, MediaFile.season, MediaFile.episode))
    works = {work.id: work for work in db.scalars(works_query)}
    libraries = {library.id: library for library in db.scalars(libraries_query)}
    plans = {}
    jobs = plan_jobs(db, summary=True)
    for plan in db.scalars(select(OrganizationPlan).order_by(OrganizationPlan.created_at.desc())):
        for entry in plan.entries:
            current = plans.get(entry["file_id"])
            job = jobs.get(plan.id)
            current_job = jobs.get(current[0].id) if current else None
            if not current or (job and job.state in {"queued", "running"}
                    and not (current_job and current_job.state in {"queued", "running"})):
                plans[entry["file_id"]] = (plan, entry)
    downloads = {identity: task for task in db.scalars(select(DownloadTask).where(
        DownloadTask.state.not_in(["archived", "cancelled"]))) for identity in task.details.get("file_ids", [])}
    result = []
    count = 0
    for media in db.scalars(files_query.order_by(MediaFile.created_at.desc())):
        work, library = works.get(media.work_id), libraries.get(media.library_id)
        kind = work.kind if work else library.kind if library else "tv"
        plan, entry = plans.get(media.id, (None, {}))
        job = jobs.get(plan.id) if plan else None
        unfinished = entry.get("status") != "completed"
        state, reason = "", ""
        # A complete archive stays out of this queue even if somebody later
        # opens another preview. Failed post-move metadata still needs attention.
        if job and unfinished and job.state in {"queued", "running"}:
            state = "running" if job.state == "running" and entry.get("status") == "running" else "queued"
            reason = "正在整理" if state == "running" else "等待整理"
        elif job and unfinished and job.state == "failed":
            state, reason = "failed", entry.get("error") or job.message
        elif plan and plan.state == "running" and unfinished:
            state = "running" if entry.get("status") == "running" else "queued"
            reason = "正在整理" if state == "running" else "等待整理"
        elif media.state == "organized" and not media.error:
            pass
        elif media.state == "missing":
            state, reason = "missing", "原文件已不存在，请检查挂载目录或重新扫描"
        elif entry.get("status") in {"conflict", "failed"}:
            state, reason = entry["status"], entry.get("error", media.error)
        elif not work or not work.confirmed:
            state, reason = "unmatched", media.error or "未能唯一确定作品，请确认匹配"
        elif media.error:
            state, reason = "failed", media.error
        elif kind == "tv" and (media.season is None or media.episode is None):
            state, reason = "unmapped", "作品已识别，季集编号仍需确认"
        elif media.id in downloads:
            download = downloads[media.id]
            if download.error:
                state, reason = "failed", download.error
            elif download.state != "ready_to_archive":
                state, reason = "matched", "下载已完成，等待确认归档"
        elif plan and plan.state in {"preview", "running"}:
            state, reason = "matched", "已手动预览，等待确认或完成归档"
        needs_attention = bool(state) and not (job and job.kind == "archive" and job.state in {"queued", "running"})
        if count_only:
            count += bool(needs_attention)
            continue
        result.append({**{column.name: getattr(media, column.name) for column in media.__table__.columns if not compact or column.name != "media_info"},
            "kind": kind, "work_title": work.title if work else Path(media.path).stem,
            "work_poster": work.poster if work else "", "work_year": work.year if work else None,
            "organization_job": {"id": job.id, "state": job.state} if job and unfinished else None,
            "organization_activity": entry.get("activity") if state == "running" else None,
            "attention_state": state, "attention_reason": reason,
            "needs_attention": needs_attention,
            "issue": state if state in {"conflict", "failed"} else "", "error": reason or media.error})
    return count if count_only else result
