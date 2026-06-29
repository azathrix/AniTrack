from __future__ import annotations

from ..download_task_service import queue_download_for_release
from ..download_worker_service import trigger_download_worker
from ..pipeline_models import ProcessorContext, ProcessorResult


def _release_subject(context: ProcessorContext, payload: dict) -> int:
    if context.subject_type == "release":
        return int(context.subject_id or 0)
    return int(payload.get("release_id") or 0)


async def process_download(context: ProcessorContext, payload: dict) -> ProcessorResult:
    release_id = _release_subject(context, payload)
    if release_id <= 0:
        return ProcessorResult.terminal("下载处理器缺少 release_id")
    result = queue_download_for_release(release_id)
    if not result.get("queued") and result.get("reason") != "已有活跃下载任务":
        return ProcessorResult.skipped(str(result.get("reason") or "未创建下载任务"))
    trigger_download_worker(delay=0)
    task = result.get("task") or {}
    return ProcessorResult.success(
        str(result.get("reason") or "已创建下载任务"),
        data={"release_id": release_id, "download_task_id": int(task.get("id") or 0)},
        next_payload={"release_id": release_id, "download_task_id": int(task.get("id") or 0)},
    )


async def process_download_presence(context: ProcessorContext, payload: dict) -> ProcessorResult:
    return await process_download(context, payload)


async def process_download_submit(context: ProcessorContext, payload: dict) -> ProcessorResult:
    return await process_download(context, payload)


async def process_download_poll(context: ProcessorContext, payload: dict) -> ProcessorResult:
    return await process_download(context, payload)


async def process_download_artifact_register(context: ProcessorContext, payload: dict) -> ProcessorResult:
    return ProcessorResult.skipped("下载产物由通用下载事件自动登记")
