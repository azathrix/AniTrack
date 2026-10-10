"""Build the manual-review queue independently from the media catalogue."""
from pathlib import Path

from sqlalchemy import select

from .models import DownloadTask, Library, MediaFile, OrganizationPlan, Work
from .organization_history import plan_jobs


def file_views(db):
    works = {work.id: work for work in db.scalars(select(Work))}
    libraries = {library.id: library for library in db.scalars(select(Library))}
    plans = {}
    jobs = plan_jobs(db)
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
    for media in db.scalars(select(MediaFile).order_by(MediaFile.created_at.desc())):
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
        result.append({**{column.name: getattr(media, column.name) for column in media.__table__.columns},
            "kind": kind, "work_title": work.title if work else Path(media.path).stem,
            "work_poster": work.poster if work else "", "work_year": work.year if work else None,
            "organization_job": {"id": job.id, "state": job.state} if job and unfinished else None,
            "attention_state": state, "attention_reason": reason,
            "needs_attention": bool(state) and not (job and job.kind == "archive" and job.state in {"queued", "running"}),
            "issue": state if state in {"conflict", "failed"} else "", "error": reason or media.error})
    return result
