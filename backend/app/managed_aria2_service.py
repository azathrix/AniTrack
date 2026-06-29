from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx

from .config import APP_DIR, DATA_DIR, MEDIA_ROOT
from .db import log


DEFAULT_RPC_PORT = 16800
ACTIVE_DOWNLOADER_KEY = "_active_downloader_json"

_process: subprocess.Popen | None = None
_signature: tuple[str, int, str, str] | None = None
_runtime_rpc: tuple[str, str] | None = None
_lock = asyncio.Lock()


def _active(settings: dict[str, str]) -> dict[str, Any]:
    try:
        value = json.loads(settings.get(ACTIVE_DOWNLOADER_KEY) or "{}")
    except json.JSONDecodeError:
        value = {}
    return value if isinstance(value, dict) else {}


def _int_value(value: Any, default: int) -> int:
    try:
        number = int(value or default)
    except (TypeError, ValueError):
        number = default
    return max(1, min(65535, number))


def _default_token() -> str:
    seed = f"{DATA_DIR.resolve()}:{MEDIA_ROOT.resolve()}"
    digest = hashlib.sha1(seed.encode("utf-8", errors="ignore")).hexdigest()[:24]
    return f"anitrack-{digest}"


def _is_blank_legacy_root(value: str) -> bool:
    normalized = value.replace("\\", "/").strip().strip("/").lower()
    return normalized in {"", "temp"}


def download_root(settings: dict[str, str], downloader: dict[str, Any] | None = None) -> Path:
    active = downloader or _active(settings)
    configured = str(active.get("download_root") or active.get("remote_dir") or "").strip()
    if _is_blank_legacy_root(configured):
        configured = str(settings.get("managed_aria2_download_root") or "").strip()
    if not configured:
        configured = str(MEDIA_ROOT / ".anitrack-downloads")
    return Path(configured).expanduser().resolve()


def rpc_port(settings: dict[str, str], downloader: dict[str, Any] | None = None) -> int:
    active = downloader or _active(settings)
    return _int_value(active.get("rpc_port") or settings.get("managed_aria2_rpc_port"), DEFAULT_RPC_PORT)


def rpc_token(settings: dict[str, str], downloader: dict[str, Any] | None = None) -> str:
    active = downloader or _active(settings)
    return str(
        active.get("token")
        or active.get("secret")
        or settings.get("managed_aria2_rpc_token")
        or _default_token()
    ).strip()


def prepare_downloader(settings: dict[str, str], downloader: dict[str, Any]) -> dict[str, Any]:
    active = dict(downloader)
    if str(active.get("type") or "").strip().lower() != "managed_aria2":
        return active
    port = rpc_port(settings, active)
    token = rpc_token(settings, active)
    root = download_root(settings, active)
    active.update(
        {
            "_backend": "aria2",
            "managed": True,
            "rpc_port": str(port),
            "rpc_url": f"http://127.0.0.1:{port}/jsonrpc",
            "url": f"http://127.0.0.1:{port}/jsonrpc",
            "token": token,
            "secret": token,
            "remote_dir": str(root),
            "download_root": str(root),
        }
    )
    return active


def is_managed(settings: dict[str, str]) -> bool:
    return str(_active(settings).get("type") or "").strip().lower() == "managed_aria2"


def _executable_name() -> str:
    return "aria2c.exe" if os.name == "nt" else "aria2c"


def _bundled_candidates() -> list[Path]:
    name = _executable_name()
    project_root = APP_DIR.parent.parent
    return [
        project_root / "bin" / "aria2" / name,
        APP_DIR.parent / "bin" / "aria2" / name,
        APP_DIR / "bin" / "aria2" / name,
    ]


def bundled_aria2c_path() -> Path | None:
    for candidate in _bundled_candidates():
        if candidate.exists() and candidate.is_file():
            return candidate
    external = shutil.which("aria2c")
    return Path(external) if external else None


def aria2c_search_report() -> str:
    candidates = [str(path) for path in _bundled_candidates()]
    candidates.append(f"PATH:{shutil.which('aria2c') or '-'}")
    return "; ".join(candidates)


async def _rpc_call(url: str, token: str, method: str, params: list[Any] | None = None, timeout: float = 2.0) -> Any:
    payload = {
        "jsonrpc": "2.0",
        "id": hashlib.sha1(f"{method}:{params}".encode()).hexdigest()[:12],
        "method": method,
        "params": ([f"token:{token}"] if token else []) + list(params or []),
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(url, json=payload)
        response.raise_for_status()
        data = response.json()
    if data.get("error"):
        message = data["error"].get("message") if isinstance(data["error"], dict) else str(data["error"])
        raise RuntimeError(message or "aria2 RPC 调用失败")
    return data.get("result")


async def _rpc_ready(url: str, token: str) -> bool:
    try:
        result = await _rpc_call(url, token, "aria2.getVersion", timeout=1.5)
    except Exception:
        return False
    return isinstance(result, dict)


def _tail(path: Path, limit: int = 1600) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    return text[-limit:]


def _runtime_dir() -> Path:
    path = DATA_DIR / "managed-aria2"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _terminate_existing() -> None:
    global _process
    if not _process or _process.poll() is not None:
        _process = None
        return
    _process.terminate()
    try:
        _process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        _process.kill()
        _process.wait(timeout=5)
    _process = None


async def ensure_running(settings: dict[str, str]) -> None:
    if not is_managed(settings):
        return
    active = prepare_downloader(settings, _active(settings))
    port = rpc_port(settings, active)
    token = rpc_token(settings, active)
    root = download_root(settings, active)
    url = str(active.get("rpc_url") or f"http://127.0.0.1:{port}/jsonrpc")
    exe = bundled_aria2c_path()
    if not exe:
        raise RuntimeError(f"内置 aria2c 不存在，已搜索: {aria2c_search_report()}")
    signature = (str(exe.resolve()), port, token, str(root))
    async with _lock:
        global _process, _signature, _runtime_rpc
        if _signature == signature and await _rpc_ready(url, token):
            _runtime_rpc = (url, token)
            return
        if _process and _process.poll() is None and _signature != signature:
            _terminate_existing()
        if await _rpc_ready(url, token):
            _signature = signature
            _runtime_rpc = (url, token)
            return

        root.mkdir(parents=True, exist_ok=True)
        runtime_dir = _runtime_dir()
        session = runtime_dir / "aria2.session"
        session.touch(exist_ok=True)
        log_path = runtime_dir / "aria2.log"
        args = [
            str(exe),
            "--enable-rpc=true",
            "--rpc-listen-all=false",
            f"--rpc-listen-port={port}",
            f"--rpc-secret={token}",
            "--rpc-allow-origin-all=true",
            f"--dir={root}",
            f"--input-file={session}",
            f"--save-session={session}",
            "--save-session-interval=30",
            "--force-save=true",
            "--continue=true",
            "--always-resume=false",
            "--auto-file-renaming=false",
            "--allow-overwrite=true",
            "--file-allocation=none",
            "--max-concurrent-downloads=5",
            "--max-connection-per-server=4",
            "--split=4",
            "--bt-enable-lpd=true",
            "--enable-dht=true",
            "--enable-dht6=false",
            "--bt-save-metadata=true",
            "--bt-load-saved-metadata=true",
            "--follow-torrent=true",
            "--seed-time=0",
            "--summary-interval=0",
            "--console-log-level=warn",
            "--log-level=warn",
            f"--log={log_path}",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        log("info", f"启动内置 aria2: port={port} dir={root}")
        _process = subprocess.Popen(
            args,
            cwd=str(runtime_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        _signature = signature
        _runtime_rpc = (url, token)
        for _ in range(40):
            if _process.poll() is not None:
                raise RuntimeError(f"内置 aria2 启动失败: {_tail(log_path) or '进程已退出'}")
            if await _rpc_ready(url, token):
                log("info", f"内置 aria2 已就绪: port={port}")
                return
            await asyncio.sleep(0.25)
        raise RuntimeError(f"内置 aria2 启动超时: {_tail(log_path) or 'RPC 未响应'}")


async def shutdown() -> None:
    global _process, _signature, _runtime_rpc
    process = _process
    if not process or process.poll() is not None:
        _process = None
        _signature = None
        _runtime_rpc = None
        return
    url, token = _runtime_rpc or ("", "")
    if url:
        try:
            await _rpc_call(url, token, "aria2.shutdown", timeout=2)
        except Exception:
            pass
    try:
        await asyncio.to_thread(process.wait, 5)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            await asyncio.to_thread(process.wait, 5)
        except subprocess.TimeoutExpired:
            process.kill()
            await asyncio.to_thread(process.wait, 5)
    _process = None
    _signature = None
    _runtime_rpc = None
