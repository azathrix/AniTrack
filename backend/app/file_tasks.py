from sqlalchemy import select
from .models import Job, OrganizationPlan


def assert_files_idle(db, file_ids, ignore_job=None):
    selected = set(file_ids)
    for job in db.scalars(select(Job).where(Job.kind.in_(["upscale", "organize", "archive"]), Job.state.in_(["queued", "running"]))):
        if job.id == ignore_job:
            continue
        if job.kind == "upscale":
            locked = {job.payload.get("file_id")}
        else:
            plan = db.get(OrganizationPlan, job.payload.get("plan_id"))
            if plan and plan.state == "completed":
                continue
            locked = {e["file_id"] for e in plan.entries} if plan else set()
        if selected.intersection(locked):
            raise ValueError("文件正在整理或超分，请等待任务结束")
