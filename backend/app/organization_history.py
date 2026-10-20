"""Organization history is independent of the media catalogue and recovery plans."""
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import load_only

from .db import set_setting
from .models import Job, MediaFile, OrganizationPlan, Setting, Work, now


HIDDEN_PREFIX = "organization_history_hidden:"


def plan_jobs(db, *, summary=False):
    result = {}
    query = select(Job).where(Job.kind.in_(["organize", "archive"])).order_by(Job.created_at.desc())
    if summary:
        query = query.options(load_only(Job.id, Job.kind, Job.state, Job.payload, Job.message))
    for job in db.scalars(query):
        identity = job.payload.get("plan_id")
        if identity:
            result.setdefault(identity, job)
    return result


def history_entries(db):
    hidden = set(db.scalars(select(Setting.key).where(Setting.key.startswith(HIDDEN_PREFIX))))
    works = {work.id: work for work in db.scalars(select(Work))}
    files = {media.id: media for media in db.scalars(select(MediaFile).options(load_only(MediaFile.id, MediaFile.work_id, MediaFile.path)))}
    jobs = plan_jobs(db)
    result = []
    for plan in db.scalars(select(OrganizationPlan).order_by(OrganizationPlan.created_at.desc())):
        job = jobs.get(plan.id)
        for entry in plan.entries:
            identity = f"{plan.id}:{entry['file_id']}"
            if entry.get("status") != "completed" or HIDDEN_PREFIX + identity in hidden:
                continue
            media = files.get(entry["file_id"])
            work_id = entry.get("work_id") or (media.work_id if media else None)
            work = works.get(work_id)
            path = entry.get("target") or (media.path if media else entry.get("source", ""))
            result.append({
                "id": identity, "plan_id": plan.id, "file_id": entry["file_id"], "work_id": work_id,
                "work_title": work.title if work else entry.get("title") or Path(path).stem,
                "work_poster": work.poster if work else "", "work_year": work.year if work else None,
                "kind": entry.get("kind") or (work.kind if work else "tv"),
                "season": entry.get("season"), "episode": entry.get("episode"),
                "episode_end": entry.get("episode_end"), "path": path, "source": entry.get("source", ""),
                "size": entry.get("size", 0), "state": "organized", "library_id": entry.get("library_id"),
                "created_at": plan.created_at,
                "completed_at": entry.get("completed_at") or (job.updated_at if job and job.state == "completed" else None),
                "attention_reason": job.result.get("warning", "") if job else "",
            })
    return sorted(result, key=lambda item: (item["completed_at"] or item["created_at"], item["id"]), reverse=True)


def cleanup_history(db, identities):
    requested = set(identities)
    completed = {f"{plan.id}:{entry['file_id']}" for plan in db.scalars(select(OrganizationPlan))
        for entry in plan.entries if entry.get("status") == "completed"}
    if not requested.issubset(completed):
        raise ValueError("只能清除已整理的记录，请刷新后重试")
    # Separate tombstones cannot be overwritten by a running plan saving its next entry.
    hidden = set(db.scalars(select(Setting.key).where(Setting.key.startswith(HIDDEN_PREFIX))))
    cleared = 0
    for identity in requested:
        key = HIDDEN_PREFIX + identity
        if key not in hidden:
            set_setting(db, key, {"cleared_at": now()})
            cleared += 1
    return {"cleared": cleared}
