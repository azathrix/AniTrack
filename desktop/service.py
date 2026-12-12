"""Private loopback services owned by one desktop process."""
import asyncio
import hmac
import json
import os
import secrets
import socket
import sys
import threading
from pathlib import Path

import uvicorn
from starlette.requests import Request
from starlette.responses import JSONResponse


def listen():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    return sock


def protect(application, port, token, grant):
    host = f"127.0.0.1:{port}"

    async def guarded(scope, receive, send):
        if scope["type"] == "lifespan":
            return await application(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close"})
        request = Request(scope, receive)
        headers = request.headers
        if (headers.get("host") != host or headers.get("origin", "http://" + host) != "http://" + host
                or not hmac.compare_digest(headers.get("x-anitrack-desktop", "").encode(), token.encode())):
            return await JSONResponse({}, 403)(scope, receive, send)
        if request.url.path == "/desktop/grant" and request.method == "POST":
            if not hmac.compare_digest(headers.get("x-anitrack-grant", "").encode(), grant.encode()):
                return await JSONResponse({}, 403)(scope, receive, send)
            from app.config import settings
            path = Path((await request.json())["path"]).resolve()
            if not path.is_dir() or path.parent == path or ";" in str(path):
                return await JSONResponse({}, 400)(scope, receive, send)
            roots = settings().roots
            if not any(path.is_relative_to(root) for root in roots):
                settings().allowed_roots += ";" + str(path)
                save_roots()
            return await JSONResponse({"path": str(path)})(scope, receive, send)
        if request.url.path.startswith("/api/v1/auth/") and request.url.path != "/api/v1/auth/status":
            return await JSONResponse({}, 404)(scope, receive, send)
        request.state.desktop_authenticated = True
        return await application(scope, receive, send)
    return guarded


def save_roots():
    from app.config import settings
    file = settings().config_dir / "folders.json"
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps([str(p) for p in settings().roots]), encoding="utf8")
    tmp.replace(file)


async def main(cfg):
    base, downloads = Path(cfg["config"]), Path(cfg["downloads"])
    base.mkdir(parents=True, exist_ok=True)
    downloads.mkdir(parents=True, exist_ok=True)
    roots = base / "folders.json"
    allowed = json.loads(roots.read_text("utf8")) if roots.exists() else []
    sockets = [listen() for _ in range(3)]
    port, browser, gpu = [sock.getsockname()[1] for sock in sockets]
    resolver_token, gpu_token = secrets.token_hex(32), secrets.token_hex(32)
    os.environ.update(ANITRICK_CONFIG_DIR=str(base), ANITRICK_STATIC_DIR=cfg["web"],
        ANITRICK_ALLOWED_ROOTS=";".join(dict.fromkeys([str(downloads), *allowed])),
        ANITRICK_RESOLVER_URL=f"http://127.0.0.1:{browser}", ANITRICK_RESOLVER_TOKEN=resolver_token,
        RESOLVER_TOKEN=resolver_token, RESOLVER_BROWSER_CHANNEL="msedge",
        UPSCALER_TOKEN=gpu_token, UPSCALER_DATA=str(base / "gpu-jobs"))
    binaries = Path(sys.executable).parent
    os.environ["PATH"] = str(binaries) + os.pathsep + os.environ.get("PATH", "")
    engine = base / "gpu" / "realesrgan-ncnn-vulkan.exe"
    if engine.is_file():
        os.environ.update(UPSCALER_ENGINE=str(engine), UPSCALER_MODELS=str(engine.parent / "models"))
    from app.main import app
    from app.security import encrypt
    from app.db import get_setting, session, set_setting
    from resolver.server import app as resolver
    from upscaler.server import app as node

    def initialize():
        with session() as db:
            if not get_setting(db, "storage").get("download_path"):
                set_setting(db, "storage", {"download_path": str(downloads)})
            prior = get_setting(db, "upscale")
            if not prior.get("url") or prior.get("local"):
                set_setting(db, "upscale", {**prior, "local": True, "url": f"http://127.0.0.1:{gpu}",
                    "secrets": encrypt({"token": gpu_token})})

    app.state.desktop_initialize = initialize
    apps = [protect(app, port, cfg["token"], cfg["grant"]), resolver, node]
    servers = [uvicorn.Server(uvicorn.Config(a, host="127.0.0.1", port=0, log_level="warning",
        access_log=False, proxy_headers=False, ws="none", timeout_graceful_shutdown=8)) for a in apps]
    running = [asyncio.create_task(s.serve(sockets=[sock])) for s, sock in zip(servers, sockets)]
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def wait_parent():
        sys.stdin.buffer.readline()
        loop.call_soon_threadsafe(stop.set)

    threading.Thread(target=wait_parent, daemon=True).start()
    try:
        while not all(s.started for s in servers):
            if stop.is_set() or any(t.done() for t in running):
                return
            await asyncio.sleep(.05)
        print(json.dumps({"port": port}), flush=True)
        await asyncio.wait([*running, asyncio.create_task(stop.wait())], return_when=asyncio.FIRST_COMPLETED)
    finally:
        for s in servers:
            s.should_exit = True
        await asyncio.gather(*running)


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    asyncio.run(main(json.loads(sys.stdin.buffer.readline())))
