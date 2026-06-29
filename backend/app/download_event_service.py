from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .database import connect
from .db import get_settings, log, now
from .download_task_service import load_userdata
from .downloader_service import settings_for_provider
from .pipeline_models import ProcessorContext
from .runtime_service import run_operation
from .sync_service import upsert_download_artifact_for_release
from .utils import row_to_dict


def _load_json(value: str) -> dict[str, Any]:
    if not value:
        return {}
    try:
        data = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _task_file_item(task: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT *
            FROM download_task_files
            WHERE task_id=?
            ORDER BY selected DESC, size DESC, id ASC
            LIMIT 1
            """,
            (int(task.get("id") or 0),),
        ).fetchone()
    if row:
        item = row_to_dict(row)
        return {
            "id": item.get("provider_file_id") or item.get("file_path") or "",
            "file_id": item.get("provider_file_id") or item.get("file_path") or "",
            "name": item.get("file_name") or Path(str(item.get("file_path") or "")).name,
            "remote_path": item.get("file_path") or "",
            "size": int(item.get("size") or 0),
        }
    remote_path = str(payload.get("remote_path") or task.get("remote_path") or "")
    name = str(payload.get("file_name") or task.get("target_name") or Path(remote_path).name)
    return {
        "id": payload.get("provider_file_id") or task.get("provider_file_id") or remote_path,
        "file_id": payload.get("provider_file_id") or task.get("provider_file_id") or remote_path,
        "name": name,
        "remote_path": remote_path,
        "size": int(payload.get("total_size") or task.get("total_size") or 0),
    }


def _mark_event_consumed(event_id: int) -> None:
    with connect() as conn:
        conn.execute("UPDATE download_task_events SET consumed_at=? WHERE id=?", (now(), event_id))


def _mark_episode_failed(task: dict[str, Any], message: str) -> None:
    userdata = load_userdata(str(task.get("userdata_json") or ""))
    entry_id = int(userdata.get("entry_id") or 0)
    episode_number = int(userdata.get("episode_number") or 0)
    if entry_id <= 0 or episode_number <= 0:
        return
    with connect() as conn:
        conn.execute(
            """
            UPDATE episode_resources
            SET status='failed', updated_at=?
            WHERE entry_id=? AND episode_number=? AND selected=1 AND downloaded=0
            """,
            (now(), entry_id, episode_number),
        )
        conn.execute(
            """
            UPDATE episodes
            SET status_note=?, updated_at=?
            WHERE entry_id=? AND episode_number=?
            """,
            (message[:500], now(), entry_id, episode_number),
        )


def _start_episode_local_sync(task: dict[str, Any], payload: dict[str, Any]) -> None:
    userdata = load_userdata(str(task.get("userdata_json") or ""))
    release_id = int(userdata.get("release_id") or 0)
    if release_id <= 0:
        return
    settings = settings_for_provider(get_settings(), str(task.get("provider") or ""))
    item = _task_file_item(task, payload)
    asset_id = upsert_download_artifact_for_release(release_id, item, settings) or 0
    if asset_id <= 0:
        raise RuntimeError("下载完成但产物登记失败")

    async def runner() -> str:
        from .processors.sync import sync_download_artifact_to_local

        context = ProcessorContext(
            task_id=0,
            pipeline_id=0,
            run_id=0,
            step_id=0,
            step_key="download_event_local_sync",
            processor_key="local_sync",
            domain_kind="",
            subject_type="download_artifact",
            subject_id=asset_id,
            attempts=0,
        )
        result = await sync_download_artifact_to_local(
            context,
            {
                "download_task_id": int(task.get("id") or 0),
                "download_artifact_id": asset_id,
                "target_path": userdata.get("target_local_path") or "",
                "total_size": int(task.get("total_size") or payload.get("total_size") or 0),
            },
            asset_id,
        )
        if result.status != "success":
            raise RuntimeError(result.message or "本地整理失败")
        return result.message or "本地整理完成"

    run_operation("整理下载产物", runner, f"download_task_id={task.get('id')} artifact_id={asset_id}")


def _sync_resource_package_item(task: dict[str, Any], payload: dict[str, Any], *, failed: bool = False) -> None:
    userdata = load_userdata(str(task.get("userdata_json") or ""))
    package_id = int(userdata.get("package_id") or 0)
    item_id = int(userdata.get("item_id") or 0)
    if package_id <= 0 or item_id <= 0:
        return
    status = "failed" if failed else "completed"
    message = str(payload.get("message") or task.get("last_error") or "")
    ts = now()
    with connect() as conn:
        conn.execute(
            """
            UPDATE resource_package_items
            SET status=?, last_error=?, updated_at=?
            WHERE id=? AND package_id=?
            """,
            (status, message[:2000] if failed else "", ts, item_id, package_id),
        )
        counts = conn.execute(
            """
            SELECT
              COUNT(*) AS total,
              SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS completed,
              SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed
            FROM resource_package_items
            WHERE package_id=?
            """,
            (package_id,),
        ).fetchone()
        total = int(counts["total"] or 0) if counts else 0
        completed = int(counts["completed"] or 0) if counts else 0
        failed_count = int(counts["failed"] or 0) if counts else 0
        package_status = "downloading"
        last_error = ""
        if total > 0 and completed + failed_count >= total and failed_count > 0:
            package_status = "failed"
            last_error = "资源包部分下载失败"
        conn.execute(
            """
            UPDATE resource_packages
            SET status=?, completed_resources=?, last_error=?, updated_at=?
            WHERE id=?
            """,
            (package_status, completed, last_error, ts, package_id),
        )
    if failed or total <= 0 or completed < total:
        return

    async def runner() -> str:
        from .resource_package_service import scan_package_async

        detail = await scan_package_async(package_id)
        files = detail.get("files") or []
        return f"资源包扫描完成: {len(files)} 个文件"

    run_operation("扫描资源包", runner, f"package_id={package_id}")


async def process_pending_download_events(limit: int = 50) -> int:
    processed = 0
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM download_task_events
            WHERE consumed_at=''
            ORDER BY id ASC
            LIMIT ?
            """,
            (max(1, int(limit or 50)),),
        ).fetchall()
    for event in rows:
        event_id = int(event["id"] or 0)
        with connect() as conn:
            task_row = conn.execute("SELECT * FROM download_tasks WHERE id=?", (int(event["task_id"] or 0),)).fetchone()
        if not task_row:
            _mark_event_consumed(event_id)
            continue
        task = row_to_dict(task_row)
        userdata = load_userdata(str(task.get("userdata_json") or ""))
        payload = _load_json(str(event["payload_json"] or ""))
        kind = str(userdata.get("kind") or task.get("kind") or "")
        event_type = str(event["event_type"] or "")
        try:
            if event_type == "download.completed":
                if kind == "episode":
                    _start_episode_local_sync(task, payload)
                elif kind == "resource_package":
                    _sync_resource_package_item(task, payload)
            elif event_type == "download.failed":
                if kind == "episode":
                    _mark_episode_failed(task, str(payload.get("message") or "下载失败"))
                elif kind == "resource_package":
                    _sync_resource_package_item(task, payload, failed=True)
            _mark_event_consumed(event_id)
            processed += 1
        except Exception as exc:
            log("error", f"下载事件处理失败: event_id={event_id} task_id={task.get('id')} error={str(exc)[:1500]}")
    return processed
