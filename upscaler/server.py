"""Run on the desktop, separately from the NAS app (one process / one GPU job)."""
import asyncio
import json
import logging
import os
import re
import secrets
import subprocess
import tempfile
import struct
import shutil
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response

from .engine import process, readiness, sha256

file_digest = sha256
ROOT = Path(os.environ.get("UPSCALER_DATA", "data/upscaler")).resolve()
STOPS = {}
BUSY = set()
LOCK = threading.RLock()
SHUTDOWN = False
LOG = logging.getLogger("upscaler.tasks")


def cancel_stored(folder):
    """Keep a small cancellation receipt so reconnecting senders cannot re-upload."""
    with LOCK:
        path = folder / "state.json"
        if not path.exists():
            raise HTTPException(404, "任务不存在")
        state = json.loads(path.read_text("utf-8"))
        state.update(state="cancelled", progress=0, cancelled_by="operator", cleanup_pending=True,
            message="已在服务端取消，原片保留", error="已在服务端取消，原片保留")
        temporary = folder / "state.tmp"
        def persist():
            with temporary.open("w", encoding="utf-8") as output:
                json.dump(state, output, ensure_ascii=False)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        persist()
        for item in folder.iterdir():
            if item.name not in {"state.json", "engine.log"}:
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
        state["cleanup_pending"] = False
        persist()
        return state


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
            if state["state"] != "queued" or "preview" in BUSY:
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
                await asyncio.to_thread(process, path.parent / ("input" + state["suffix"]), output, state["height"], stop, report, **({"model": state["model"]} if state.get("model") else {}))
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
    try:
        return read(identity)
    except HTTPException as exc:
        part = directory(identity) / "upload.part"
        if exc.status_code == 404 and part.exists():
            exc.headers = {"Upload-Offset": str(part.stat().st_size)}
        raise


@app.put("/tasks/{identity}/input")
async def upload(identity: str, request: Request, height: int, suffix: str, sha256: str,
                 client: str = "unknown", name: str = "", offset: int = 0, model: str = ""):
    folder = directory(identity)
    if height not in {720, 1080, 1440, 2160} or suffix not in {".mp4", ".mkv"} or not re.fullmatch(r"[a-f0-9]{64}", sha256):
        raise HTTPException(400, "任务参数不正确")
    if client not in {"unknown", "anitrick", "windows"} or len(name) > 255:
        raise HTTPException(400, "任务来源参数不正确")
    if (folder / "state.json").exists():
        state = read(identity)
        if (state["source_hash"], state["height"], state["suffix"]) != (sha256, height, suffix):
            raise HTTPException(409, "任务参数已改变")
        return state
    if identity in BUSY:
        raise HTTPException(409, "正在接收原片")
    ready = readiness(model) if model else readiness()
    if not ready["ready"]:
        raise HTTPException(503, ready["error"])
    BUSY.add(identity)
    folder.mkdir(parents=True, exist_ok=True)
    temporary = folder / "upload.part"
    try:
        if offset and (not temporary.exists() or temporary.stat().st_size != offset):
            raise HTTPException(409, "上传偏移量已变化")
        with temporary.open("ab" if offset else "wb") as output:
            async for chunk in request.stream():
                if shutil.disk_usage(folder).free < len(chunk) + 128 * 1024 * 1024:
                    raise HTTPException(507, "台式机磁盘空间不足")
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if await asyncio.to_thread(file_digest, temporary) != sha256:
            temporary.unlink(missing_ok=True)
            raise HTTPException(400, "原片传输校验失败")
        os.replace(temporary, folder / ("input" + suffix))
        state = {"state": "queued", "progress": 0, "height": height, "suffix": suffix, "source_hash": sha256,
            "client": client, "name": name, "model": model}
        write(identity, state)
        return state
    finally:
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
    if folder.exists():
        try:
            shutil.rmtree(folder)
        except OSError as exc:
            raise HTTPException(503, "任务缓存正在使用，稍后重试清理") from exc
    return {"ok": True}


@app.post("/tasks/{identity}/cancel")
async def cancel_task(identity: str):
    folder = directory(identity)
    read(identity)
    if identity in BUSY:
        if identity not in STOPS:
            raise HTTPException(409, "正在上传，请稍后取消")
        STOPS[identity].set()
        while identity in BUSY:
            await asyncio.sleep(0.2)
    # No await between changing queued state and cleanup: the runner cannot claim it.
    try:
        return cancel_stored(folder)
    except OSError as exc:
        raise HTTPException(503, "任务已停止，但缓存仍在使用，请稍后重试") from exc


def preview_png(data, height, model):
    width, original = struct.unpack(">II", data[16:24])
    if not width or not original or width > 4096 or width > original * 4 or not original < height <= original * 4:
        raise HTTPException(400, "原片尺寸不适合此目标")
    scale = 4 if model == "realesrgan-x4plus-anime" else max(2, (height + original - 1) // original)
    engine = os.environ.get("UPSCALER_ENGINE", "realesrgan-ncnn-vulkan")
    models = os.environ.get("UPSCALER_MODELS", str(Path(engine).parent / "models"))
    with tempfile.TemporaryDirectory(dir=ROOT) as directory:
        source, result = Path(directory)/"source.png", Path(directory)/"result.png"
        source.write_bytes(data)
        args = [engine, "-i", str(source), "-o", str(result), "-n", model, "-m", models, "-s", str(scale), "-t", "256"]
        if os.environ.get("UPSCALER_GPU"):
            args.extend(["-g", os.environ["UPSCALER_GPU"]])
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        subprocess.run(args, timeout=50, capture_output=True, check=True, **options)
        return subprocess.run(["ffmpeg", "-v", "error", "-i", str(result), "-vf", f"scale=-2:{height}:flags=lanczos",
            "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"], timeout=15,
            capture_output=True, check=True, **options).stdout


@app.post("/preview")
async def preview(request: Request, height: int, model: str = ""):
    ready = readiness(model) if model else readiness()
    if not ready["ready"]:
        raise HTTPException(503, ready["error"])
    if BUSY or STOPS:
        raise HTTPException(409, "请在节点空闲时预览")
    if height not in {720, 1080, 1440, 2160} or int(request.headers.get("content-length", "0")) not in range(24, 16777217):
        raise HTTPException(400, "预览参数无效")
    BUSY.add("preview")
    try:
        data = await request.body()
        if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) < 24:
            raise HTTPException(400, "预览需要 PNG 图片")
        result = await asyncio.to_thread(preview_png, data, height, ready["model"])
        return Response(result, media_type="image/png")
    finally:
        BUSY.discard("preview")
