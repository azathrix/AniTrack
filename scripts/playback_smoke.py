"""Resolve a previously selected source and decode it through the authenticated playback proxy.

Uses an isolated database, a loopback-only server and a few video packets; never queues downloads.
"""
import asyncio
import gc
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import uvicorn

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root / "backend"))
preview = root / "data/preview/config"
with sqlite3.connect(f"file:{(preview / 'anitrick.db').as_posix()}?mode=ro", uri=True) as source:
    candidates = source.execute("SELECT uri, details FROM download_tasks WHERE state='archived' ORDER BY created_at").fetchall()
    selected = next((row for row in candidates if json.loads(row[1]).get("builtin") and json.loads(row[1]).get("rule_id")), None)
    if not selected:
        raise SystemExit("No previously selected website source available")
    document = json.loads(source.execute("SELECT document FROM rules WHERE id=?", (json.loads(selected[1])["rule_id"],)).fetchone()[0])

if os.name == "nt":
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        os.environ["PATH"] = os.path.expandvars(winreg.QueryValueEx(key, "Path")[0]) + os.pathsep + os.environ["PATH"]
ffprobe = shutil.which("ffprobe")
if not ffprobe:
    raise SystemExit("ffprobe is required")

with tempfile.TemporaryDirectory(prefix="anitrick-playback-smoke-") as temp:
    os.environ.update(ANITRICK_CONFIG_DIR=str(Path(temp) / "config"), ANITRICK_ALLOWED_ROOTS=temp,
        ANITRICK_SCHEDULER="false", ANITRICK_RESOLVER_URL="http://127.0.0.1:8090",
        ANITRICK_RESOLVER_TOKEN=(preview / "resolver.token").read_text("utf-8").strip())
    from app.main import app
    from app.playback import new_session
    from app.resources import KazumiProvider

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, timeout_graceful_shutdown=5))
    thread = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("Isolated server did not start")
        time.sleep(.1)
    try:
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        with httpx.Client(base_url=base) as http:
            http.post("/api/v1/auth/setup", json={"username": "smoke", "password": secrets.token_urlsafe(24)}).raise_for_status()
            print("Resolving selected website episode", flush=True)
            media = asyncio.run(KazumiProvider(document).resolve(selected[0]))
            stream = new_session(media)
            cookie = http.cookies.get("anitrick_session")
            result = subprocess.run([ffprobe, "-v", "error", "-headers", f"Cookie: anitrick_session={cookie}\r\n",
                "-read_intervals", "%+#1", "-select_streams", "v:0", "-show_entries", "stream=codec_name,width,height",
                "-of", "json", base + stream["url"]], capture_output=True, timeout=90)
            info = json.loads(result.stdout or b"{}")
            if result.returncode or not info.get("streams"):
                raise RuntimeError("Playback proxy probe failed (upstream credentials omitted)")
            print(json.dumps({"type": stream["type"], "streams": info["streams"]}), flush=True)
            http.post(f"/api/v1/playback/sessions/{stream['session_id']}/close", headers={"X-Anitrick-Request": "1"}).raise_for_status()
            assert http.get(stream["url"]).status_code == 410
            assert http.get("/api/v1/downloads").json() == []
            print("PASS: authenticated playback, video probe and session cleanup; no download created", flush=True)
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        from app import db
        if db.engine:
            db.engine.dispose()
        gc.collect()
