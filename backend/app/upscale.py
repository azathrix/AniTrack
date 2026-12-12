"""Authenticated remote GPU jobs. Only the NAS is allowed to replace library files."""
import asyncio
import os
import shutil
from datetime import datetime, timedelta, timezone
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
    retention_days: int = Field(default=0, ge=0, le=365)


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
    return {"retention_days": value.get("retention_days", 0), "url": value.get("url", ""), "automatic": value.get("automatic", False),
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
        if previous.get("local") and data.url == previous.get("url") and not data.token:
            value["local"] = True
        value["secrets"] = encrypt({"token": data.token}) if data.token else (
            "" if previous.get("local") and not value.get("local") else previous.get("secrets", ""))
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
    if files:
        policy = get_setting(db, "upscale_policy:" + str(files[0].work_id))
        value = {**value, **{k: v for k, v in policy.items() if v}}
    existing = {j.payload.get("file_id") for j in db.scalars(select(Job).where(
        Job.kind == "upscale", Job.state.in_(["queued", "running"])))}
    added, skipped = [], 0
    eligible = [media.id for media in files if media.id not in existing and int(next(
        (s.get("height", 0) for s in media.media_info.get("streams", []) if s.get("codec_type") == "video"), 0)) < value.get("height", 1080)]
    if eligible:
        from .file_tasks import assert_files_idle
        assert_files_idle(db, eligible)
        managed = {fid for details in db.scalars(select(DownloadTask.details).where(
            DownloadTask.downloader_id.is_not(None))) if not details.get("detached") for fid in details.get("file_ids", [])}
        if managed.intersection(eligible):
            raise ValueError("文件仍由下载器管理，请先停止做种并整理")
    for media in files:
        stream = next((s for s in media.media_info.get("streams", []) if s.get("codec_type") == "video"), {})
        if media.id in existing or int(stream.get("height", 0)) >= value.get("height", 1080):
            skipped += 1
            continue
        if media.state not in {"matched", "organized"}:
            raise ValueError("请先匹配完整的媒体文件")
        path = checked_path(media.path, True)
        if path.suffix.lower() not in {".mp4", ".mkv"}:
            raise ValueError("当前超分支持 MP4、MKV 文件，其他封装请先转换")
        job = Job(kind="upscale", payload={"file_id": media.id, "work_id": media.work_id,
            "model": value.get("model", ""), "retention_days": value.get("retention_days", 0),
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
def list_tasks(work_id: str | None = None, page: int = 0, status: str = "", season_pages: str = "{}", task_id: str = ""):
    with session() as db:
        from .pagination import task_page
        if page < 0:
            raise ValueError("页码无效")
        query = task_query(status)
        if task_id:
            query = query.where(Job.id == task_id)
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
            "priority": bool(j.payload.get("priority")), "eta": j.payload.get("eta"),
            "height": j.payload["height"], "cancel_requested": j.payload.get("cancel_requested", False)}
            for j in jobs if not j.payload.get("hidden") and (not work_id or j.payload.get("work_id") == work_id)]
        if pagination:
            # Compare only like-for-like jobs, including episodes on other pages.
            from sqlalchemy import func
            current = db.execute(select(Job.payload, MediaFile.season).join(MediaFile,
                MediaFile.id == Job.payload["file_id"].as_string()).where(Job.kind == "upscale",
                Job.state == "running")).first()
            if current and current[0].get("sample_seconds"):
                payload, season = current
                count = db.scalar(select(func.count()).select_from(Job).join(MediaFile,
                    MediaFile.id == Job.payload["file_id"].as_string()).where(Job.kind == "upscale",
                    Job.state == "queued", MediaFile.work_id == payload["work_id"], MediaFile.season == season,
                    Job.payload["height"].as_integer() == payload["height"],
                    func.coalesce(Job.payload["model"].as_string(), "") == payload.get("model", "")))
                pagination["summary"] = {"minutes": max(1, round((payload["eta"] + count * payload["sample_seconds"])/60)),
                    "work_id": payload["work_id"], "season": season, "count": count + 1}
            return {"items": items, **pagination}
        return items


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
    if job.state == "cancelled":
        path = checked_path(job.payload["path"])
        path.with_name(f".{path.stem}.{identity}.upscale-part{path.suffix}").unlink(missing_ok=True)
    return {"ok": True}


def cancelled(identity):
    with session() as db:
        job = db.get(Job, identity)
        return not job or job.payload.get("cancel_requested", False)


async def cleanup_remote(identity):
    """A durable cleanup outbox: hiding a row must not abandon its GPU job."""
    with session() as db:
        job = db.get(Job, identity)
        if not job or job.payload.get("remote_cleanup_done"):
            return True
        value = job.payload.get("remote_node") or get_setting(db, "upscale")
    try:
        async with connection(value) as remote:
            response = await remote.delete(f"/tasks/{identity}", timeout=10)
            if response.status_code != 404:
                response.raise_for_status()
    except (httpx.HTTPError, ValueError):
        with session() as db:
            job = db.get(Job, identity)
            if job:
                job.payload = {**job.payload, "remote_cleanup_retry_at": (
                    datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()}
        return False
    with session() as db:
        job = db.get(Job, identity)
        if job:
            job.payload = {**job.payload, "remote_cleanup_done": True}
    return True


async def reconcile_remote_tasks():
    """Only reconcile this NAS's terminal IDs, never another client's jobs."""
    with session() as db:
        cutoff = datetime.now(timezone.utc).isoformat()
        identities = [j.id for j in db.scalars(select(Job).where(Job.kind == "upscale",
            Job.state.in_(["completed", "cancelled", "failed"])).order_by(Job.updated_at))
            if not j.payload.get("remote_cleanup_done") and (j.state in {"completed", "cancelled"} or j.payload.get("hidden"))
            and j.payload.get("remote_cleanup_retry_at", "") <= cutoff][:20]
    for identity in identities:
        await cleanup_remote(identity)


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
    value = payload.get("remote_node") or config()
    status = None
    if not result.get("replacement"):
        async with connection(value) as remote:
            status = await remote.get(f"/tasks/{identity}")
            if status.status_code != 404:
                status.raise_for_status()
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
        job.payload = {**job.payload, "source_hash": current_hash, "remote_cleanup_done": False,
            "remote_node": {key: value[key] for key in ("url", "secrets") if key in value}}
    async with connection(value) as remote:
        preserve = False
        offset = 0
        async def chunks():
            with path.open("rb") as source:
                source.seek(offset)
                while chunk := await asyncio.to_thread(source.read, 1024 * 1024):
                    if cancelled(identity):
                        raise ValueError("任务已取消，原文件保留")
                    yield chunk
        try:
            if cancelled(identity):
                return {"cancelled": True}
            report(0.01, "连接台式机，准备传输原片")
            # PUT is idempotent: a reconnect never creates a second GPU job.
            if status is None:
                status = await remote.get(f"/tasks/{identity}")
            if status.status_code == 404:
                offset = int(status.headers.get("Upload-Offset", 0))
                if not 0 <= offset < path.stat().st_size:
                    offset = 0
                response = await remote.put(f"/tasks/{identity}/input", params={"height": payload["height"],
                    "offset": offset, "model": payload.get("model", ""), "suffix": path.suffix.lower(), "sha256": current_hash, "client": "anitrick", "name": path.name[:255]}, content=chunks(),
                    headers={"Content-Type": "application/octet-stream", "Content-Length": str(path.stat().st_size - offset)})
                response.raise_for_status()
            else:
                status.raise_for_status()
            while True:
                if cancelled(identity):
                    return {"cancelled": True}
                response = await remote.get(f"/tasks/{identity}")
                response.raise_for_status()
                state = response.json()
                if payload.get("model") and state.get("model") != payload["model"]:
                    raise ValueError("节点未确认所选模型，请更新台式机节点后重新提交")
                if state.get("source_hash") != current_hash:
                    raise ValueError("节点原片校验不一致，未替换文件")
                if state["state"] == "completed":
                    break
                if state["state"] == "cancelled":
                    with session() as db:
                        job = db.get(Job, identity)
                        job.payload = {**job.payload, "cancel_requested": True}
                    return {"cancelled": True}
                if state["state"] == "failed":
                    await remote.delete(f"/tasks/{identity}")
                    raise ValueError(state.get("error") or "台式机处理失败，原文件保留")
                eta = (state.get("metrics") or {}).get("eta_seconds")
                if eta is not None:
                    with session(immediate=True) as db:
                        job = db.get(Job, identity)
                        job.payload = {**job.payload, "eta": eta,
                            "sample_seconds": eta + state["metrics"].get("elapsed_seconds", 0)}
                report(0.05 + state.get("progress", 0) * 0.85, state.get("message", "台式机超分中"))
                await asyncio.sleep(3)
            report(0.92, "取回视频，校验音轨与时长")
            received = partial.stat().st_size if partial.exists() else 0
            if received >= state["size"]:
                received = 0
            if shutil.disk_usage(path.parent).free < state["size"] - received + 64 * 1024 * 1024:
                raise ValueError("媒体磁盘空间不足，原片保留；释放空间后可重试取回结果")
            async with remote.stream("GET", f"/tasks/{identity}/output", headers={"Range": f"bytes={received}-"} if received else {}) as response:
                response.raise_for_status()
                with partial.open("ab" if received and response.status_code == 206 else "wb") as output:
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
            if payload.get("retention_days"):
                backup = path.with_name(f".{identity}.original{path.suffix}")
                if not backup.exists():
                    os.link(path, backup)
                elif not backup.samefile(path):
                    raise ValueError("原片备份路径冲突")
                with session() as db:
                    set_setting(db, "original:" + identity, {"path": str(backup), "sha256": current_hash,
                        "expires": (datetime.now(timezone.utc) + timedelta(days=payload["retention_days"])).isoformat()})
            os.replace(partial, path)
            with session() as db:
                media = db.get(MediaFile, payload["file_id"])
                media.size, media.mtime, media.media_info = path.stat().st_size, path.stat().st_mtime, after
            await cleanup_remote(identity)
            return {"height": payload["height"], "sha256": state["sha256"], "size": path.stat().st_size}
        except (httpx.TransportError, asyncio.CancelledError):
            preserve = True
            raise
        finally:
            if not preserve or cancelled(identity):
                partial.unlink(missing_ok=True)
            if cancelled(identity):
                await cleanup_remote(identity)


class Policy(BaseModel):
    height: int = 0
    model: str = ""


def check_policy(data):
    if data.height not in (0, 720, 1080, 1440, 2160) or data.model not in ("", "realesr-animevideov3", "realesrgan-x4plus-anime"):
        raise ValueError("模型或分辨率无效")


@router.get("/policy/{work_id}", response_model=Policy)
def policy(work_id: str):
    with session() as db:
        return get_setting(db, "upscale_policy:" + work_id)


@router.put("/policy/{work_id}")
def save_policy(work_id: str, data: Policy):
    check_policy(data)
    with session() as db:
        if not db.get(Work, work_id):
            raise ValueError("作品不存在")
        set_setting(db, "upscale_policy:" + work_id, data.model_dump())
    return {"ok": True}


@router.post("/tasks/{identity}/priority")
def prioritize(identity: str):
    with session(immediate=True) as db:
        job = db.get(Job, identity)
        if not job or job.kind != "upscale" or job.state != "queued":
            raise ValueError("只能调整排队任务")
        job.payload = {**job.payload, "priority": datetime.now(timezone.utc).isoformat(), "retry_at": None}
        job.message = "优先处理"
    return {"ok": True}


@router.post("/preview/{file_id}")
async def preview(file_id: str, data: Policy):
    import base64
    import subprocess
    check_policy(data)
    with session() as db:
        media = db.get(MediaFile, file_id)
        if not media or media.state not in {"matched", "organized"}:
            raise ValueError("文件未就绪")
        path = checked_path(media.path, True)
    value = config()
    info = await probe(path)
    duration = float(info.get("format", {}).get("duration", 0))
    pairs = []
    async with connection(value) as remote:
        for fraction in (0.25, 0.65):
            frame = await asyncio.to_thread(subprocess.run, ["ffmpeg", "-v", "error", "-ss", str(duration*fraction),
                "-i", str(path), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                capture_output=True, timeout=30)
            if frame.returncode or not frame.stdout:
                raise ValueError("无法提取预览帧")
            res = await remote.post("/preview", params={"height": data.height or value.get("height", 1080),
                "model": data.model}, content=frame.stdout, timeout=75)
            res.raise_for_status()
            pairs.append([base64.b64encode(blob).decode() for blob in (frame.stdout, res.content)])
    return {"pairs": pairs}
