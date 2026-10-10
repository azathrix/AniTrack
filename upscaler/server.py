"""Run on the desktop, separately from the NAS app (one process / one GPU job)."""
import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

from .engine import process, readiness, sha256

ROOT = Path(os.environ.get("UPSCALER_DATA", "data/upscaler")).resolve()
STOPS = {}
BUSY = set()
LOCK = threading.RLock()
SHUTDOWN = False
LOG = logging.getLogger("upscaler.tasks")


def directory(identity):
    if not re.fullmatch(r"[a-f0-9]{32}", identity):
        raise HTTPException(400, "任务 ID 不正确")
    return ROOT / identity


def read(identity):
    with LOCK:
        path = directory(identity) / "state.json"
        if not path.exists():
            raise HTTPException(404, "任务不存在")
        return json.loads(path.read_text("utf-8"))


def write(identity, data):
    with LOCK:
        folder = directory(identity)
        folder.mkdir(parents=True, exist_ok=True)
        temporary = folder / "state.tmp"
        with temporary.open("w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False)
            output.flush()
            os.fsync(output.fileno())
        # Windows readers and antivirus can briefly deny replacement of an open file.
        for attempt in range(10):
            try:
                os.replace(temporary, folder / "state.json")
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.025 * (attempt + 1))


def authenticate(request: Request):
    token = os.environ.get("UPSCALER_TOKEN", "")
    if len(token) < 24:
        raise HTTPException(503, "请配置至少 24 位的 UPSCALER_TOKEN")
    if not secrets.compare_digest(request.headers.get("authorization", ""), "Bearer " + token):
        raise HTTPException(401, "节点令牌错误")


async def runner():
    while True:
        for path in sorted(ROOT.glob("*/state.json")):
            if SHUTDOWN:
                return
            identity = path.parent.name
            try:
                state = read(identity)
            except HTTPException as exc:
                if exc.status_code == 404:
                    continue
                raise
            if state["state"] != "queued":
                continue
            stop = STOPS.setdefault(identity, threading.Event())
            BUSY.add(identity)
            last_log = 0.0
            latest_metrics = {}
            def report(progress, message, metrics=None, identity=identity, state=state):
                nonlocal last_log, latest_metrics
                latest_metrics = metrics or latest_metrics
                write(identity, {**state, "state": "running", "progress": progress, "message": message,
                    "metrics": latest_metrics})
                if time.monotonic() - last_log >= 15:
                    LOG.info("任务 %s · %.1f%% · %s", identity[:12], progress * 100, message)
                    last_log = time.monotonic()
            output = path.parent / ("output" + state["suffix"])
            try:
                report(0, "准备 GPU 超分")
                await asyncio.to_thread(process, path.parent / ("input" + state["suffix"]), output, state["height"], stop, report)
                write(identity, {**state, "state": "completed", "progress": 1, "size": output.stat().st_size,
                    "sha256": await asyncio.to_thread(sha256, output), "metrics": latest_metrics})
                LOG.info("任务 %s 已完成，等待 NAS 取回", identity[:12])
            except Exception as exc:  # noqa: BLE001 - persist failure and keep the task runner available
                output.unlink(missing_ok=True)
                if SHUTDOWN and stop.is_set():
                    write(identity, {**state, "state": "queued", "progress": 0, "message": "服务已停止，等待重启"})
                    LOG.info("任务 %s 已保留，等待服务重启", identity[:12])
                else:
                    write(identity, {**state, "state": "cancelled" if stop.is_set() else "failed", "error": str(exc)})
                    LOG.warning("任务 %s：%s", identity[:12], exc)
            finally:
                BUSY.discard(identity)
                STOPS.pop(identity, None)
        await asyncio.sleep(1)


@asynccontextmanager
async def lifespan(app):
    global SHUTDOWN
    SHUTDOWN = False
    ROOT.mkdir(parents=True, exist_ok=True)
    for path in ROOT.glob("*/state.json"):
        state = read(path.parent.name)
        if state["state"] == "running":
            write(path.parent.name, {**state, "state": "queued", "progress": 0})
    task = asyncio.create_task(runner())
    yield
    SHUTDOWN = True
    for stop in STOPS.values():
        stop.set()
    # Wait for the worker thread to release subprocesses before stopping the event loop.
    while BUSY:
        await asyncio.sleep(0.2)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


app = FastAPI(title="番剧助手 · 台式机超分节点", lifespan=lifespan, dependencies=[Depends(authenticate)])


@app.get("/health")
def health():
    return readiness()


@app.get("/tasks/{identity}")
def status(identity: str):
    return read(identity)


@app.put("/tasks/{identity}/input")
async def upload(identity: str, request: Request, height: int, suffix: str, sha256: str):
    folder = directory(identity)
    if height not in {720, 1080, 1440, 2160} or suffix not in {".mp4", ".mkv"} or not re.fullmatch(r"[a-f0-9]{64}", sha256):
        raise HTTPException(400, "任务参数不正确")
    if (folder / "state.json").exists():
        state = read(identity)
        if (state["source_hash"], state["height"], state["suffix"]) != (sha256, height, suffix):
            raise HTTPException(409, "任务参数已改变")
        return state
    if identity in BUSY:
        raise HTTPException(409, "正在接收原片")
    if not readiness()["ready"]:
        raise HTTPException(503, readiness()["error"])
    BUSY.add(identity)
    folder.mkdir(parents=True, exist_ok=True)
    temporary = folder / "upload.part"
    try:
        checksum = hashlib.sha256()
        with temporary.open("wb") as output:
            async for chunk in request.stream():
                if shutil.disk_usage(folder).free < len(chunk) + 128 * 1024 * 1024:
                    raise HTTPException(507, "台式机磁盘空间不足")
                checksum.update(chunk)
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if checksum.hexdigest() != sha256:
            raise HTTPException(400, "原片传输校验失败")
        os.replace(temporary, folder / ("input" + suffix))
        state = {"state": "queued", "progress": 0, "height": height, "suffix": suffix, "source_hash": sha256}
        write(identity, state)
        return state
    finally:
        temporary.unlink(missing_ok=True)
        BUSY.discard(identity)


@app.get("/tasks/{identity}/output")
def output(identity: str):
    state = read(identity)
    if state["state"] != "completed":
        raise HTTPException(409, "尚未完成")
    return FileResponse(directory(identity) / ("output" + state["suffix"]))


@app.delete("/tasks/{identity}")
async def remove(identity: str):
    folder = directory(identity)
    if identity in BUSY:
        if identity not in STOPS:
            raise HTTPException(409, "正在上传，请稍后重试")
        STOPS[identity].set()
        while identity in BUSY:
            await asyncio.sleep(0.2)
    shutil.rmtree(folder, ignore_errors=True)
    return {"ok": True}
