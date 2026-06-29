from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .database import connect
from .db import get_settings, log, now
from .download_task_service import (
    FINAL_DOWNLOAD_STATUSES,
    canonical_download_status,
    record_download_event,
)
from .downloader_service import (
    backend_key,
    list_remote_files,
    list_tasks,
    needs_poll,
    remote_file_id,
    settings_for_provider,
    submit_download,
)


_active_jobs: dict[int, asyncio.Task] = {}
_runner_task: asyncio.Task | None = None
_wakeup_tasks: set[asyncio.Task] = set()
CLAIMABLE_STATUSES = {"pending", "submitting", "downloading"}


def _parse_time(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _is_due(value: str) -> bool:
    parsed = _parse_time(value)
    if parsed is None:
        return True
    return parsed <= datetime.now(timezone.utc)


def _seconds_until(value: str) -> float:
    parsed = _parse_time(value)
    if parsed is None:
        return 0
    return max(0.0, (parsed - datetime.now(timezone.utc)).total_seconds())


def _retry_after(seconds: int = 15) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=max(3, seconds))).isoformat()


def download_concurrency() -> int:
    settings = get_settings()
    try:
        value = int(settings.get("download_concurrency") or 2)
    except (TypeError, ValueError):
        value = 2
    return max(1, min(12, value))


def trigger_download_worker(delay: float = 0) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    global _runner_task
    if _runner_task and not _runner_task.done():
        return

    async def runner() -> None:
        if delay > 0:
            await asyncio.sleep(delay)
        await run_download_worker()

    _runner_task = loop.create_task(runner())


def _schedule_download_worker_wakeup(delay: float) -> None:
    if delay <= 0:
        trigger_download_worker(delay=0)
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def wakeup() -> None:
        await asyncio.sleep(delay)
        trigger_download_worker(delay=0)

    task = loop.create_task(wakeup())
    _wakeup_tasks.add(task)
    task.add_done_callback(lambda finished: _wakeup_tasks.discard(finished))


def cancel_download_job_worker(task_id: int) -> bool:
    task = _active_jobs.get(task_id)
    if not task or task.done():
        return False
    task.cancel()
    return True


def cancel_all_download_workers() -> int:
    count = 0
    for task_id, task in list(_active_jobs.items()):
        if task.done():
            continue
        task.cancel()
        count += 1
    return count


async def run_download_worker(limit: int | None = None) -> int:
    capacity = max(1, int(limit or download_concurrency()))
    scheduled = 0
    free_slots = max(0, capacity - len(_active_jobs))
    if free_slots <= 0:
        return 0
    rows = _claimable_jobs(free_slots)
    for row in rows:
        task_id = int(row["id"] or 0)
        if task_id <= 0 or task_id in _active_jobs:
            continue
        task = asyncio.create_task(process_download_job(task_id))
        _active_jobs[task_id] = task
        task.add_done_callback(lambda finished, job_id=task_id: _download_job_done(job_id, finished))
        scheduled += 1
    await asyncio.sleep(0)
    return scheduled


def _download_job_done(task_id: int, task: asyncio.Task) -> None:
    _active_jobs.pop(task_id, None)
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        log("error", f"下载任务后台执行失败: task_id={task_id} error={str(exc)[:2000]}")
    trigger_download_worker(delay=0)


def _claimable_jobs(limit: int) -> list[Any]:
    placeholders = ",".join("?" for _ in CLAIMABLE_STATUSES)
    active_ids = set(_active_jobs)
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT *
            FROM download_tasks
            WHERE status IN ({placeholders})
            ORDER BY CASE status
              WHEN 'downloading' THEN 0
              WHEN 'submitting' THEN 1
              WHEN 'pending' THEN 2
              ELSE 3
            END, updated_at ASC, id ASC
            LIMIT ?
            """,
            (*CLAIMABLE_STATUSES, max(1, int(limit) * 4)),
        ).fetchall()
    result = []
    for row in rows:
        task_id = int(row["id"] or 0)
        if task_id in active_ids:
            continue
        if not _is_due(str(row["retry_after"] or "")):
            continue
        result.append(row)
        if len(result) >= limit:
            break
    return result


def _task_row(task_id: int):
    with connect() as conn:
        return conn.execute("SELECT * FROM download_tasks WHERE id=?", (task_id,)).fetchone()


def _update_task(task_id: int, **fields: Any) -> None:
    if not fields:
        return
    assignments = ", ".join(f"{key}=?" for key in fields)
    values = list(fields.values())
    values.append(task_id)
    with connect() as conn:
        conn.execute(f"UPDATE download_tasks SET {assignments} WHERE id=?", values)


def _remote_task_progress(remote: dict[str, Any]) -> dict[str, int]:
    raw = remote.get("raw") if isinstance(remote.get("raw"), dict) else {}
    progress_value = remote.get("progress", raw.get("progress"))
    progress = 0
    if progress_value not in (None, ""):
        try:
            number = float(progress_value)
            progress = int(number * 100) if number <= 1 else int(number)
        except (TypeError, ValueError):
            progress = 0
    total = 0
    downloaded = 0
    speed = 0
    eta = 0
    for key in ("total_size", "totalSize", "totalLength", "size"):
        if raw.get(key) not in (None, ""):
            try:
                total = max(total, int(float(raw.get(key))))
            except (TypeError, ValueError):
                pass
    for key in ("downloaded", "completedLength", "completed", "downloaded_size"):
        if raw.get(key) not in (None, ""):
            try:
                downloaded = max(downloaded, int(float(raw.get(key))))
            except (TypeError, ValueError):
                pass
    for key in ("downloadSpeed", "dlspeed", "speed"):
        if raw.get(key) not in (None, ""):
            try:
                speed = max(speed, int(float(raw.get(key))))
            except (TypeError, ValueError):
                pass
    if speed > 0 and total > downloaded:
        eta = max(0, int((total - downloaded) / speed))
    return {
        "progress": max(0, min(99, progress)),
        "total_size": total,
        "downloaded_size": downloaded,
        "speed_bytes": speed,
        "eta_seconds": eta,
    }


def _remote_status(remote: dict[str, Any]) -> str:
    phase = str(remote.get("phase") or "")
    if phase == "PHASE_TYPE_COMPLETE":
        return "completed"
    if phase == "PHASE_TYPE_ERROR":
        return "failed"
    return "downloading"


def _requires_remote_completion(settings: dict[str, str]) -> bool:
    return backend_key(settings) in {"aria2", "qb"}


def _remote_name(row) -> str:
    name = str(row["target_name"] or "").strip()
    if name:
        return name
    return Path(str(row["source_ref"] or "")).name


def _select_candidate(files: list[dict[str, Any]], target_name: str) -> dict[str, Any] | None:
    candidates = [item for item in files if not item.get("is_dir")]
    if not candidates:
        return None
    if target_name:
        target_base = Path(target_name).name
        exact = next((item for item in candidates if str(item.get("name") or "") == target_base), None)
        if exact:
            return exact
    video_suffixes = {".mkv", ".mp4", ".avi", ".mov", ".wmv", ".ts", ".m2ts", ".flv", ".webm"}
    video = next((item for item in candidates if Path(str(item.get("name") or "")).suffix.lower() in video_suffixes), None)
    return video or candidates[0]


def _upsert_task_file(task_id: int, file_item: dict[str, Any], *, selected: bool = False) -> None:
    path = str(file_item.get("remote_path") or file_item.get("path") or file_item.get("name") or "")
    name = str(file_item.get("name") or Path(path).name)
    if not path and not name:
        return
    ts = now()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO download_task_files
              (task_id, provider_file_id, file_path, file_name, size, selected, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id, file_path) DO UPDATE SET
              provider_file_id=excluded.provider_file_id,
              file_name=excluded.file_name,
              size=excluded.size,
              selected=CASE WHEN excluded.selected=1 THEN 1 ELSE download_task_files.selected END,
              updated_at=excluded.updated_at
            """,
            (
                task_id,
                remote_file_id(file_item),
                path or name,
                name,
                int(file_item.get("size") or file_item.get("Size") or 0),
                1 if selected else 0,
                ts,
                ts,
            ),
        )


async def _scan_download_files(settings: dict[str, str], row) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    target_dir = str(row["target_dir"] or "")
    if not target_dir:
        return None, []
    try:
        files = await list_remote_files(settings, target_dir, recursive=True)
    except Exception as exc:
        log("warn", f"下载目标目录扫描失败: task_id={row['id']} target_dir={target_dir} error={str(exc)[:1000]}")
        return None, []
    selected = _select_candidate(files, str(row["target_name"] or ""))
    for item in files:
        if item.get("is_dir"):
            continue
        _upsert_task_file(int(row["id"]), item, selected=selected is item)
    return selected, files


async def _complete_task(task_id: int, row, selected: dict[str, Any] | None, files: list[dict[str, Any]]) -> None:
    selected_name = str((selected or {}).get("name") or row["target_name"] or _remote_name(row))
    selected_path = str((selected or {}).get("remote_path") or row["remote_path"] or "")
    provider_file_id = remote_file_id(selected or {}) or str(row["provider_file_id"] or "")
    total = sum(int(item.get("size") or item.get("Size") or 0) for item in files if not item.get("is_dir"))
    if selected and int(selected.get("size") or selected.get("Size") or 0) > 0:
        total = int(selected.get("size") or selected.get("Size") or 0)
    ts = now()
    _update_task(
        task_id,
        status="completed",
        phase="completed",
        provider_file_id=provider_file_id,
        remote_path=selected_path,
        retry_after="",
        last_error="",
        progress=100,
        progress_text="下载完成",
        total_size=max(0, total),
        downloaded_size=max(0, total),
        updated_at=ts,
        last_seen_at=ts,
    )
    record_download_event(
        task_id,
        "download.completed",
        {
            "file_name": selected_name,
            "remote_path": selected_path,
            "provider_file_id": provider_file_id,
            "total_size": max(0, total),
        },
    )
    log("info", f"下载任务完成: task_id={task_id} title={row['title'] or '-'} file={selected_name or '-'}")
    try:
        from .download_event_service import process_pending_download_events

        await process_pending_download_events()
    except Exception as exc:
        log("warn", f"下载事件处理失败: task_id={task_id} error={str(exc)[:1000]}")


async def _submit_task(task_id: int, row, settings: dict[str, str]) -> None:
    source = str(row["source_ref"] or "")
    target_dir = str(row["target_dir"] or "")
    target_name = str(row["target_name"] or "")
    if not source:
        _update_task(
            task_id,
            status="failed",
            phase="failed",
            last_error="缺少下载链接",
            progress_text="缺少下载链接",
            updated_at=now(),
            last_seen_at=now(),
        )
        record_download_event(task_id, "download.failed", {"message": "缺少下载链接"})
        return
    _update_task(task_id, status="submitting", phase="submitting", progress=1, progress_text="正在提交下载器", updated_at=now())
    result = await submit_download(settings, source, target_dir, target_name)
    submission_id = ""
    provider_file_id = ""
    if isinstance(result, dict):
        submission_id = str(result.get("task_id") or result.get("id") or "")
        provider_file_id = str(result.get("file_id") or result.get("file", {}).get("id") or result.get("id") or "")
    _update_task(
        task_id,
        status="downloading",
        phase="downloading",
        submission_id=submission_id,
        provider_file_id=provider_file_id,
        progress=5,
        progress_text="下载器已接收任务",
        updated_at=now(),
        last_seen_at=now(),
    )


async def process_download_job(task_id: int) -> None:
    row = _task_row(task_id)
    if not row:
        return
    status = canonical_download_status(str(row["status"] or "pending"))
    if status in FINAL_DOWNLOAD_STATUSES or status == "paused":
        return
    if not _is_due(str(row["retry_after"] or "")):
        return
    settings = settings_for_provider(get_settings(), str(row["provider"] or ""))
    require_remote_completion = _requires_remote_completion(settings)
    attempts = int(row["attempts"] or 0) + 1
    _update_task(task_id, attempts=attempts, updated_at=now(), last_seen_at=now())
    try:
        if status in {"pending", "submitting"} or not str(row["submission_id"] or ""):
            if not require_remote_completion:
                selected, files = await _scan_download_files(settings, row)
                if selected:
                    await _complete_task(task_id, row, selected, files)
                    return
            await _submit_task(task_id, row, settings)
            row = _task_row(task_id)
            if not row:
                return

        if not require_remote_completion:
            selected, files = await _scan_download_files(settings, row)
            if selected:
                await _complete_task(task_id, row, selected, files)
                return

        message = "等待下载器完成"
        progress_fields: dict[str, Any] = {}
        if needs_poll(settings):
            remote_tasks = await list_tasks(settings)
            submission_id = str(row["submission_id"] or "")
            provider_file_id = str(row["provider_file_id"] or "")
            remote = next(
                (
                    item
                    for item in remote_tasks
                    if str(item.get("id") or "") in {submission_id, provider_file_id}
                    or str(item.get("file_id") or "") == provider_file_id
                ),
                None,
            )
            if remote:
                remote_status = _remote_status(remote)
                if remote_status == "failed":
                    raise RuntimeError(str(remote.get("message") or "下载器任务失败"))
                progress_fields = _remote_task_progress(remote)
                message = str(remote.get("message") or "下载中")
                if remote_status == "completed":
                    selected, files = await _scan_download_files(settings, row)
                    if selected:
                        await _complete_task(task_id, row, selected, files)
                    else:
                        fallback = {
                            "id": remote.get("file_id") or remote.get("id") or "",
                            "file_id": remote.get("file_id") or "",
                            "name": remote.get("name") or str(row["target_name"] or ""),
                            "remote_path": remote.get("remote_path") or remote.get("file_id") or "",
                            "size": progress_fields.get("total_size") or 0,
                        }
                        _upsert_task_file(task_id, fallback, selected=True)
                        await _complete_task(task_id, row, fallback, [fallback])
                    return
            else:
                message = "下载器任务已提交，等待状态回传" if require_remote_completion else "下载器任务已提交，等待文件出现"
        retry_after = _retry_after(15)
        fields = {
            "status": "downloading",
            "phase": "downloading",
            "retry_after": retry_after,
            "progress_text": message[:500],
            "updated_at": now(),
            "last_seen_at": now(),
        }
        fields.update({key: value for key, value in progress_fields.items() if value})
        _update_task(task_id, **fields)
        _schedule_download_worker_wakeup(_seconds_until(retry_after))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        terminal = attempts >= 3
        status = "failed" if terminal else "downloading"
        retry_after = "" if terminal else _retry_after(30)
        message = str(exc)[:2000]
        _update_task(
            task_id,
            status=status,
            phase=status,
            retry_after=retry_after,
            last_error=message if terminal else "",
            progress_text=message[:500],
            updated_at=now(),
            last_seen_at=now(),
        )
        if terminal:
            record_download_event(task_id, "download.failed", {"message": message})
            log("error", f"下载任务失败: task_id={task_id} error={message}")
            try:
                from .download_event_service import process_pending_download_events

                await process_pending_download_events()
            except Exception as event_exc:
                log("warn", f"下载失败事件处理失败: task_id={task_id} error={str(event_exc)[:1000]}")
        else:
            _schedule_download_worker_wakeup(_seconds_until(retry_after))
