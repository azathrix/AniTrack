"""Loopback-only control UI; the token-authenticated NAS API remains on 8091."""
import asyncio
import logging
import re
import urllib.error
import urllib.request
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from .controller import NodeController, machine_snapshot, task_snapshot
from .engine import readiness
from .runtime import InstanceLock, Settings, configure, local_addresses

PRESETS = {
    "conservative": {"batch_frames": 48, "pipeline_batches": 2, "load_threads": 1, "process_threads": 1,
        "save_threads": 2, "tile_size": 128, "encoder": "auto", "quality": 18, "cpu_preset": "fast"},
    "balanced": {"batch_frames": 96, "pipeline_batches": 3, "load_threads": 2, "process_threads": 2,
        "save_threads": 4, "tile_size": 256, "encoder": "auto", "quality": 18, "cpu_preset": "fast"},
    "fast": {"batch_frames": 192, "pipeline_batches": 3, "load_threads": 2, "process_threads": 3,
        "save_threads": 4, "tile_size": 256, "encoder": "auto", "quality": 18, "cpu_preset": "veryfast"},
}


class RecentLogs(logging.Handler):
    def __init__(self, token):
        super().__init__()
        self.lines = deque(maxlen=300)
        self.token = token
        self.setFormatter(logging.Formatter("%(asctime)s  %(levelname)s  %(message)s", "%H:%M:%S"))

    def emit(self, record):
        self.lines.append(self.format(record).replace(self.token, "[已隐藏]"))


def create_app(root, port=8092, auto_start=True):
    settings = Settings.load(root)
    token = configure(root, settings)
    node = NodeController(root)
    recent = RecentLogs(token)
    machine = {}
    settings_lock = asyncio.Lock()

    def external_node():
        if node.alive:
            return False
        try:
            with InstanceLock(root / "data/upscaler/node.lock"):
                return False
        except RuntimeError:
            return True

    async def monitor():
        while True:
            try:
                machine.update(await asyncio.to_thread(machine_snapshot, root))
            except Exception:
                logging.getLogger("upscaler").exception("读取硬件信息失败")
            await asyncio.sleep(5)

    @asynccontextmanager
    async def lifespan(app):
        for name in ("upscaler", "uvicorn.error"):
            logging.getLogger(name).addHandler(recent)
        telemetry = asyncio.create_task(monitor())
        if auto_start and not external_node():
            node.start(settings)
        elif external_node():
            logging.getLogger("upscaler").info("检测到已有命令行节点，页面仅监控其任务；在原控制台停止后可从此页启动。")
        try:
            yield
        finally:
            node.stop()
            while node.alive:
                await asyncio.sleep(0.1)
            telemetry.cancel()
            await asyncio.gather(telemetry, return_exceptions=True)
            for name in ("upscaler", "uvicorn.error"):
                logging.getLogger(name).removeHandler(recent)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.node = node
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Host checking also blocks DNS rebinding. Mutations require a non-simple header.
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if not request.client or request.client.host not in {"127.0.0.1", "::1", "testclient"} or host not in allowed_hosts:
            return JSONResponse({"detail": "控制面板仅限台式机本机访问"}, status_code=403)
        if origin and origin not in {f"http://{host}" for host in allowed_hosts}:
            return JSONResponse({"detail": "不允许跨站访问"}, status_code=403)
        if request.method != "GET" and request.headers.get("x-node-control") != "1":
            return JSONResponse({"detail": "请求来源校验失败"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'"
        return response

    @app.get("/")
    async def index():
        return FileResponse(Path(__file__).parent / "web_assets/index.html")

    @app.get("/assets/{name}")
    async def assets(name: str):
        if name not in {"app.js", "style.css"}:
            raise HTTPException(404)
        return FileResponse(Path(__file__).parent / "web_assets" / name)

    @app.get("/api/status")
    async def status():
        hosts = local_addresses() if settings.host == "0.0.0.0" else [settings.host]
        external = external_node()
        return {"state": "external" if external else node.state, "error": "" if external else node.error,
            "alive": node.alive or external, "external": external, "task_cancel": True, "engine": readiness(),
            "machine": machine, "tasks": await asyncio.to_thread(task_snapshot, root),
            "addresses": [f"http://{host}:{settings.port}" for host in hosts or ["127.0.0.1"]]}

    @app.get("/api/settings")
    async def get_settings():
        return {"settings": asdict(settings), "presets": PRESETS}

    @app.put("/api/settings")
    async def save_settings(request: Request):
        nonlocal settings
        async with settings_lock:
            if node.alive or external_node():
                raise HTTPException(409, "请先停止服务，再保存设置；当前视频会在下次启动后从头处理")
            try:
                data = await request.json()
                if not isinstance(data, dict) or set(data) - Settings.__dataclass_fields__.keys():
                    raise ValueError("设置包含未知字段")
                updated = Settings(**{**asdict(settings), **data}).validate(root)
                if updated.port == port:
                    raise ValueError("节点端口不能与 Web 控制面板端口相同")
                await asyncio.to_thread(updated.save, root)
                configure(root, updated)
                settings = updated
            except (ValueError, TypeError, AttributeError) as exc:
                raise HTTPException(422, str(exc)) from exc
            logging.getLogger("upscaler").info("性能设置已保存，下次启动使用：模型 %s，批次 %s，流水线 %s，编码器 %s",
                settings.model, settings.batch_frames, settings.pipeline_batches, settings.encoder)
            return {"ok": True}

    @app.post("/api/start")
    async def start():
        async with settings_lock:
            if external_node():
                raise HTTPException(409, "已有独立节点运行，请先在原控制台按 Ctrl+C 停止")
            node.start(settings)
        return {"state": node.state}

    @app.post("/api/stop")
    async def stop():
        if external_node():
            raise HTTPException(409, "此节点由另一个控制台启动，请在原控制台按 Ctrl+C 停止")
        node.stop()
        return {"state": node.state}

    @app.post("/api/tasks/{identity}/cancel")
    async def cancel_task(identity: str):
        if not re.fullmatch(r"[a-f0-9]{32}", identity):
            raise HTTPException(400, "任务 ID 不正确")
        async with settings_lock:
            # An OS lock also guards against another launcher starting during disk cleanup.
            if not node.alive:
                ownership = InstanceLock(root / "data/upscaler/node.lock")
                try:
                    ownership.acquire()
                except RuntimeError:
                    pass
                else:
                    try:
                        from .server import cancel_stored
                        return await asyncio.to_thread(cancel_stored, root / "data/upscaler/tasks" / identity)
                    except OSError as exc:
                        raise HTTPException(503, "缓存仍在使用，请稍后重试") from exc
                    finally:
                        ownership.release()
            host = "127.0.0.1" if settings.host == "0.0.0.0" else settings.host
            def request_cancel():
                request = urllib.request.Request(f"http://{host}:{settings.port}/tasks/{identity}/cancel",
                    method="POST", headers={"Authorization": "Bearer " + token})
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                try:
                    with opener.open(request, timeout=60):
                        return {"ok": True}
                except urllib.error.HTTPError as exc:
                    message = "节点版本不支持取消或任务已不存在，请更新节点后重试" if exc.code == 404 else "节点未能取消任务，请稍后重试"
                    raise HTTPException(exc.code, message) from exc
                except (OSError, urllib.error.URLError) as exc:
                    raise HTTPException(503, "无法连接节点，请检查节点端口后重试；未删除任务文件") from exc
            return await asyncio.to_thread(request_cancel)

    @app.get("/api/token")
    async def read_token():
        return {"token": token}

    @app.get("/api/logs")
    async def logs():
        recent.acquire()
        try:
            return {"text": "\n".join(recent.lines)}
        finally:
            recent.release()

    @app.get("/api/tasks/{identity}/log")
    async def engine_log(identity: str):
        if not re.fullmatch(r"[a-f0-9]{32}", identity):
            raise HTTPException(400, "任务 ID 不正确")
        def tail():
            path = root / "data/upscaler/tasks" / identity / "engine.log"
            try:
                with path.open("rb") as source:
                    source.seek(max(0, path.stat().st_size - 20000))
                    return source.read().decode("utf-8", errors="replace").replace(token, "[已隐藏]")
            except FileNotFoundError:
                return "暂无引擎日志，或任务已由 NAS 取回并清理。"
        return {"text": await asyncio.to_thread(tail)}

    return app
