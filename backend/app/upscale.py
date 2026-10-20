"""Authenticated remote GPU jobs. Only the NAS is allowed to replace library files."""
import asyncio
import os
import shutil
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import get_setting, session, set_setting
from .media import probe
from .models import DownloadTask, Job, MediaFile, Work
from .network import http_url
from .paths import checked_path, digest
from .security import decrypt, encrypt, require_admin

router = APIRouter(prefix="/api/v1/upscale", dependencies=[Depends(require_admin)])


class NodeInput(BaseModel):
    url: str = ""
    token: str = ""
    automatic: bool = False
    height: int = 1080


class Selection(BaseModel):
    work_id: str
    file_ids: list[str] = Field(min_length=1, max_length=2000)


def config():
    with session() as db:
        return get_setting(db, "upscale")


def connection(value):
    if not value.get("url") or not value.get("secrets"):
        raise ValueError("请先在设置 → AI 超分中配置台式机节点")
    return httpx.AsyncClient(base_url=value["url"].rstrip("/"), timeout=60, trust_env=False,
        headers={"Authorization": "Bearer " + decrypt(value["secrets"])["token"]})


@router.get("/settings")
def read_settings():
    value = config()
    return {"url": value.get("url", ""), "automatic": value.get("automatic", False),
            "height": value.get("height", 1080), "configured": bool(value.get("secrets"))}


@router.put("/settings")
def save_settings(data: NodeInput):
    if data.height not in {720, 1080, 1440, 2160}:
        raise ValueError("目标高度须为 720、1080、1440 或 2160")
    if data.url:
        http_url(data.url)
    value = data.model_dump(exclude={"token"})
    with session() as db:
        previous = get_setting(db, "upscale")
        value["secrets"] = encrypt({"token": data.token}) if data.token else previous.get("secrets", "")
        if data.automatic and (not data.url or not value["secrets"]):
            raise ValueError("开启自动超分前请填写节点地址和令牌")
        set_setting(db, "upscale", value)
    return {"ok": True}


@router.post("/test")
async def test_node(data: NodeInput | None = None):
    value = config()
    if data is not None:
        http_url(data.url)
        if not data.token and data.url.rstrip("/") != value.get("url", "").rstrip("/"):
            raise ValueError("更换节点地址后请填写令牌")
        value = {**value, "url": data.url, "secrets": encrypt({"token": data.token}) if data.token else value.get("secrets", "")}
    async with connection(value) as remote:
        response = await remote.get("/health")
        response.raise_for_status()
        result = response.json()
        if not result.get("ready"):
            raise ValueError(result.get("error", "节点尚未准备就绪"))
        return result


def enqueue_files(db, files, value):
    if not value.get("url") or not value.get("secrets"):
        raise ValueError("请先配置超分节点")
    existing = {j.payload.get("file_id") for j in db.scalars(select(Job).where(
        Job.kind == "upscale", Job.state.in_(["queued", "running"])))}
    added, skipped = [], 0
    for media in files:
        stream = next((s for s in media.media_info.get("streams", []) if s.get("codec_type") == "video"), {})
        if media.id in existing or int(stream.get("height", 0)) >= value.get("height", 1080):
            skipped += 1
            continue
        from .file_tasks import assert_files_idle
        assert_files_idle(db, [media.id])
        if any(media.id in task.details.get("file_ids", []) and task.downloader_id and not task.details.get("detached")
               for task in db.scalars(select(DownloadTask))):
            raise ValueError("文件仍由下载器管理，请先停止做种并整理")
        if media.state not in {"matched", "organized"}:
            raise ValueError("请先匹配完整的媒体文件")
        path = checked_path(media.path, True)
        if path.suffix.lower() not in {".mp4", ".mkv"}:
            raise ValueError("当前超分支持 MP4、MKV 文件，其他封装请先转换")
        job = Job(kind="upscale", payload={"file_id": media.id, "work_id": media.work_id,
            "path": str(path), "height": value.get("height", 1080)}, message="等待台式机超分")
        db.add(job)
        db.flush()
        existing.add(media.id)
        added.append(job.id)
    return {"job_ids": added, "skipped": skipped}


@router.post("/tasks")
def submit(data: Selection):
    with session() as db:
        files = list(db.scalars(select(MediaFile).where(MediaFile.id.in_(data.file_ids), MediaFile.work_id == data.work_id)))
        if len(files) != len(set(data.file_ids)):
            raise ValueError("部分文件不存在或不属于当前作品")
        return enqueue_files(db, files, get_setting(db, "upscale"))


@router.get("/tasks")
def list_tasks(work_id: str | None = None, page: int = 0, status: str = "", season_pages: str = "{}"):
    with session() as db:
        from .pagination import task_page
        if page < 0:
            raise ValueError("页码无效")
        query = task_query(status)
        if work_id:
            query = query.where(Job.payload["work_id"].as_string() == work_id)
        pagination = None
        if page:
            query, pagination = task_page(db, query, Job, Job.payload["work_id"].as_string(), MediaFile.season, page, season_pages)
        jobs = list(db.scalars(query))
        files = {f.id: f for f in db.scalars(select(MediaFile).where(MediaFile.id.in_([j.payload.get("file_id") for j in jobs])))}
        works = {w.id: w.title for w in db.scalars(select(Work).where(Work.id.in_([j.payload.get("work_id") for j in jobs])))}
        items = [{"id": j.id, "state": j.state, "progress": j.progress, "message": j.message,
            "work_id": j.payload.get("work_id"), "work_title": works.get(j.payload.get("work_id"), ""),
            "season": files[j.payload.get("file_id")].season if j.payload.get("file_id") in files else None,
            "file_id": j.payload.get("file_id"), "name": Path(j.payload["path"]).name,
            "height": j.payload["height"], "cancel_requested": j.payload.get("cancel_requested", False)}
            for j in jobs if not j.payload.get("hidden") and (not work_id or j.payload.get("work_id") == work_id)]
        return {"items": items, **pagination} if pagination else items



def task_query(status=""):
    query = select(Job).outerjoin(MediaFile, MediaFile.id == Job.payload["file_id"].as_string()).where(
        Job.kind == "upscale", Job.payload["hidden"].as_boolean().is_not(True)).order_by(Job.created_at.desc(), Job.id.desc())
    return query.where(Job.state == status) if status else query



@router.get("/tasks/selection")
def select_tasks(work_id: str, season: str = "", status: str = ""):
    from .pagination import task_selection
    with session() as db:
        return task_selection(db, task_query(status), Job, Job.payload["work_id"].as_string(), MediaFile.season, work_id, season)


@router.post("/tasks/{identity}/cleanup")
def cleanup(identity: str):
    with session() as db:
        job = db.get(Job, identity)
        if not job or job.kind != "upscale" or job.state not in {"completed", "cancelled", "failed"}:
            raise ValueError("只能清理已完成、已取消或失败的任务")
        job.payload = {**job.payload, "hidden": True}
    return {"ok": True}


@router.post("/tasks/{identity}/cancel")
def cancel(identity: str):
    with session() as db:
        job = db.get(Job, identity)
        if not job or job.kind != "upscale" or job.payload.get("hidden") or job.state not in {"queued", "running", "failed"}:
            raise ValueError("任务不可取消")
        if job.state == "running" and job.result.get("replacement"):
            raise ValueError("正在写回文件，请等待完成")
        job.payload = {**job.payload, "cancel_requested": True}
        job.message = "正在取消，原文件保留"
        if job.state in {"queued", "failed"}:
            job.state = "cancelled"
            job.message = "已取消，原文件保留"
    return {"ok": True}


def cancelled(identity):
    with session() as db:
        return db.get(Job, identity).payload.get("cancel_requested", False)


def validate_result(before, after, height):
    def streams(info, kind):
        return [s for s in info.get("streams", []) if s.get("codec_type") == kind]
    video = streams(after, "video")
    if len(video) != 1 or video[0].get("height") != height:
        raise ValueError("返回视频的分辨率不正确，原片已保留")
    for kind in ("audio", "subtitle", "attachment"):
        if len(streams(before, kind)) != len(streams(after, kind)):
            raise ValueError("返回视频缺少音轨、字幕或附件，原片已保留")
    old = float(before.get("format", {}).get("duration", 0))
    new = float(after.get("format", {}).get("duration", 0))
    if old <= 0 or abs(old - new) > max(0.5, old * 0.001):
        raise ValueError("返回视频时长校验失败，原片已保留")
    original_video = streams(before, "video")[0]
    expected_ratio = original_video["width"] / original_video["height"]
    if abs(video[0]["width"] / height - expected_ratio) > 0.01:
        raise ValueError("返回视频画面比例不正确，原片已保留")


async def process(identity, report):
    with session() as db:
        job = db.get(Job, identity)
        payload, result = dict(job.payload), dict(job.result)
        media = db.get(MediaFile, payload["file_id"])
        if not media or media.path != payload["path"] or media.state not in {"matched", "organized"}:
            raise ValueError("文件已移动或匹配发生变化，请重新选择")
    path = checked_path(payload["path"], True)
    partial = path.with_name(f".{path.stem}.{identity}.upscale-part{path.suffix}")
    current_hash = await asyncio.to_thread(digest, path)
    # A crash after os.replace but before database commit is recovered without reprocessing.
    replacement = result.get("replacement")
    if replacement and current_hash == replacement["sha256"]:
        with session() as db:
            media = db.get(MediaFile, payload["file_id"])
            media.size, media.mtime, media.media_info = path.stat().st_size, path.stat().st_mtime, replacement["info"]
        return {**result, "recovered": True}
    if payload.get("source_hash") and payload["source_hash"] != current_hash:
        raise ValueError("原文件在超分期间发生变化，未覆盖，请重新选择文件")
    before = await probe(path)
    if before.get("warning"):
        raise ValueError("无法检查原视频，请检查 ffprobe")
    video = next((s for s in before.get("streams", []) if s.get("codec_type") == "video"), {})
    if video.get("height", 0) >= payload["height"]:
        return {"skipped": "原片已达到目标分辨率"}
    with session() as db:
        job = db.get(Job, identity)
        job.payload = {**job.payload, "source_hash": current_hash}
    async with connection(config()) as remote:
        async def chunks():
            with path.open("rb") as source:
                while chunk := await asyncio.to_thread(source.read, 1024 * 1024):
                    if cancelled(identity):
                        raise ValueError("任务已取消，原文件保留")
                    yield chunk
        try:
            if cancelled(identity):
                return {"cancelled": True}
            report(0.01, "连接台式机，准备传输原片")
            # PUT is idempotent: a reconnect never creates a second GPU job.
            status = await remote.get(f"/tasks/{identity}")
            if status.status_code == 404:
                response = await remote.put(f"/tasks/{identity}/input", params={"height": payload["height"],
                    "suffix": path.suffix.lower(), "sha256": current_hash}, content=chunks(),
                    headers={"Content-Type": "application/octet-stream", "Content-Length": str(path.stat().st_size)})
                response.raise_for_status()
            else:
                status.raise_for_status()
            while True:
                if cancelled(identity):
                    await remote.delete(f"/tasks/{identity}")
                    return {"cancelled": True}
                response = await remote.get(f"/tasks/{identity}")
                response.raise_for_status()
                state = response.json()
                if state.get("source_hash") != current_hash:
                    raise ValueError("节点原片校验不一致，未替换文件")
                if state["state"] == "completed":
                    break
                if state["state"] in {"failed", "cancelled"}:
                    await remote.delete(f"/tasks/{identity}")
                    raise ValueError(state.get("error") or "台式机处理失败，原文件保留")
                report(0.05 + state.get("progress", 0) * 0.85, state.get("message", "台式机超分中"))
                await asyncio.sleep(3)
            report(0.92, "取回视频，校验音轨与时长")
            if shutil.disk_usage(path.parent).free < state["size"] + 64 * 1024 * 1024:
                raise ValueError("媒体磁盘空间不足，原片保留；释放空间后可重试取回结果")
            async with remote.stream("GET", f"/tasks/{identity}/output") as response:
                response.raise_for_status()
                with partial.open("wb") as output:
                    async for chunk in response.aiter_bytes(1024 * 1024):
                        if cancelled(identity):
                            return {"cancelled": True}
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
            if partial.stat().st_size != state["size"] or await asyncio.to_thread(digest, partial) != state["sha256"]:
                raise ValueError("取回文件完整性校验失败，原片保留")
            after = await probe(partial)
            validate_result(before, after, payload["height"])
            if await asyncio.to_thread(digest, path) != current_hash:
                raise ValueError("原文件已变化，未覆盖")
            with session() as db:
                job = db.get(Job, identity)
                if job.payload.get("cancel_requested"):
                    return {"cancelled": True}
                media = db.get(MediaFile, payload["file_id"])
                if media.path != str(path) or media.state not in {"matched", "organized"}:
                    raise ValueError("文件归属已改变，未覆盖")
                job.result = {"replacement": {"sha256": state["sha256"], "info": after}}
            # Same-directory temporary file makes replacement atomic on the NAS filesystem.
            shutil.copymode(path, partial)
            os.replace(partial, path)
            with session() as db:
                media = db.get(MediaFile, payload["file_id"])
                media.size, media.mtime, media.media_info = path.stat().st_size, path.stat().st_mtime, after
            try:
                await remote.delete(f"/tasks/{identity}")
            except httpx.HTTPError:
                pass  # A retained desktop cache must not turn a successful replacement into failure.
            return {"height": payload["height"], "sha256": state["sha256"], "size": path.stat().st_size}
        finally:
            partial.unlink(missing_ok=True)
            if cancelled(identity):
                try:
                    await remote.delete(f"/tasks/{identity}")
                except httpx.HTTPError:
                    pass
