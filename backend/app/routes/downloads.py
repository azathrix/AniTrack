from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

from ..database import connect
from ..db import log, now
from ..download_task_service import download_overview, list_download_tasks, load_userdata
from ..download_worker_service import cancel_download_job_worker, trigger_download_worker


router = APIRouter()


@router.get("/api/download-tasks")
async def api_download_tasks() -> dict[str, Any]:
    tasks = list_download_tasks()
    return {"items": tasks, "overview": download_overview(tasks)}


@router.post("/api/download-tasks/{task_id}/cancel")
async def api_cancel_download_task(task_id: int) -> dict[str, Any]:
    ts = now()
    with connect() as conn:
        row = conn.execute("SELECT * FROM download_tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="下载任务不存在")
        userdata = load_userdata(str(row["userdata_json"] or ""))
        entry_id = int(userdata.get("entry_id") or 0)
        episode_number = int(userdata.get("episode_number") or 0)
        target_local_path = str(userdata.get("target_local_path") or "")
        conn.execute(
            """
            UPDATE download_tasks
            SET status='cancelled', phase='cancelled', retry_after='', last_error='用户取消下载', updated_at=?
            WHERE id=?
            """,
            (ts, task_id),
        )
        if entry_id > 0 and episode_number > 0:
            conn.execute(
                """
                UPDATE episode_resources
                SET status='cancelled', updated_at=?
                WHERE entry_id=? AND episode_number=? AND selected=1 AND downloaded=0
                """,
                (ts, entry_id, episode_number),
            )
            conn.execute(
                "UPDATE episodes SET status_note='下载任务已取消', updated_at=? WHERE entry_id=? AND episode_number=?",
                (ts, entry_id, episode_number),
            )
    worker_cancelled = cancel_download_job_worker(task_id)
    if target_local_path:
        partial_path = Path(target_local_path).with_name(f"{Path(target_local_path).name}.anitrack.part")
        try:
            if partial_path.exists() and partial_path.is_file():
                partial_path.unlink()
        except OSError as exc:
            log("warn", f"下载临时文件清理失败: task_id={task_id} path={partial_path} error={str(exc)[:500]}")
    log("warn", f"下载任务已取消: task_id={task_id}")
    return {
        "status": "cancelled",
        "worker_cancelled": worker_cancelled,
        "message": "下载任务已取消",
    }


@router.post("/api/download-tasks/{task_id}/retry")
async def api_retry_download_task(task_id: int) -> dict[str, Any]:
    with connect() as conn:
        cursor = conn.execute(
            """
            UPDATE download_tasks
            SET status='pending', phase='pending', attempts=0, submission_id='', provider_file_id='',
                retry_after='', last_error='', progress=0, progress_text='排队中', updated_at=?
            WHERE id=? AND status IN ('failed','cancelled','paused')
            """,
            (now(), task_id),
        )
        changed = cursor.rowcount if cursor.rowcount is not None else 0
    if changed <= 0:
        return {"status": "skipped", "message": "该任务当前不可重试"}
    trigger_download_worker(delay=0)
    return {"status": "started", "message": "下载任务已重新排队"}


@router.post("/api/download-tasks/clear-completed")
async def api_clear_completed_download_tasks() -> dict[str, Any]:
    with connect() as conn:
        rows = conn.execute("SELECT id FROM download_tasks WHERE status IN ('completed', 'cancelled')").fetchall()
        ids = [int(row["id"] or 0) for row in rows]
        for task_id in ids:
            conn.execute("DELETE FROM download_task_files WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM download_task_events WHERE task_id=?", (task_id,))
        cursor = conn.execute("DELETE FROM download_tasks WHERE status IN ('completed', 'cancelled')")
        count = cursor.rowcount if cursor.rowcount is not None else 0
    log("info", f"已清除完成/取消下载任务: {count} 条")
    return {"status": "deleted", "count": count, "message": f"已清除 {count} 条完成/取消任务"}


@router.delete("/api/download-tasks/{task_id}")
async def api_delete_download_task(task_id: int) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM download_tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="下载任务不存在")
        status = str(row["status"] or "")
        if status in {"pending", "submitting", "downloading"}:
            raise HTTPException(status_code=400, detail="下载任务仍在运行，请先取消")
        conn.execute("DELETE FROM download_task_files WHERE task_id=?", (task_id,))
        conn.execute("DELETE FROM download_task_events WHERE task_id=?", (task_id,))
        conn.execute("DELETE FROM download_tasks WHERE id=?", (task_id,))
    return {"status": "deleted", "message": "下载任务已删除"}
