from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from .db import log
from .library import bool_setting


def _active(settings: dict[str, str]) -> dict[str, Any]:
    try:
        value = json.loads(settings.get("_active_downloader_json") or "{}")
    except json.JSONDecodeError:
        value = {}
    return value if isinstance(value, dict) else {}


def rpc_url(settings: dict[str, str]) -> str:
    active = _active(settings)
    return str(active.get("rpc_url") or active.get("url") or "http://127.0.0.1:6800/jsonrpc").strip()


def rpc_token(settings: dict[str, str]) -> str:
    active = _active(settings)
    return str(active.get("token") or active.get("secret") or "").strip()


def _token_arg(settings: dict[str, str]) -> list[str]:
    token = rpc_token(settings)
    return [f"token:{token}"] if token else []


async def _rpc(settings: dict[str, str], method: str, params: list[Any] | None = None) -> Any:
    payload = {
        "jsonrpc": "2.0",
        "id": hashlib.sha1(f"{method}:{params}".encode()).hexdigest()[:12],
        "method": method,
        "params": [*_token_arg(settings), *(params or [])],
    }
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(rpc_url(settings), json=payload)
        response.raise_for_status()
        data = response.json()
    if data.get("error"):
        message = data["error"].get("message") if isinstance(data["error"], dict) else str(data["error"])
        raise RuntimeError(message or "aria2 RPC 调用失败")
    return data.get("result")


def _proxy_url(settings: dict[str, str]) -> str:
    active = _active(settings)
    return str(active.get("proxy") or settings.get("rss_proxy") or "").strip()


def _skip_tls_verify(settings: dict[str, str]) -> bool:
    active = _active(settings)
    value = active.get("skip_tls_verify")
    if value in (None, ""):
        value = active.get("insecure")
    if value in (None, ""):
        value = settings.get("aria2_skip_tls_verify") or ""
    return bool_setting(str(value).lower()) if value not in (None, "") else False


def _download_options(settings: dict[str, str], target_dir: str, name: str = "") -> dict[str, Any]:
    options: dict[str, Any] = {
        "dir": target_dir,
        "continue": "true",
        "always-resume": "false",
        "max-tries": "5",
        "retry-wait": "5",
        "connect-timeout": "30",
        "timeout": "60",
        "disable-ipv6": "true",
        "user-agent": "Mozilla/5.0 AniTrack/0.1",
    }
    proxy = _proxy_url(settings)
    if proxy:
        options["all-proxy"] = proxy
    if _skip_tls_verify(settings):
        options["check-certificate"] = "false"
    if name:
        options["out"] = name
    return options


def _looks_like_torrent_url(source: str) -> bool:
    text = str(source or "").strip()
    if not text.lower().startswith(("http://", "https://")):
        return False
    parsed = urlparse(text)
    path = parsed.path.lower()
    host = parsed.netloc.lower()
    return path.endswith(".torrent") or ("mikanani.me" in host and "/download/" in path)


async def _fetch_torrent_bytes(settings: dict[str, str], source: str) -> bytes:
    proxy = _proxy_url(settings) or None
    verify = not _skip_tls_verify(settings)
    async with httpx.AsyncClient(timeout=60, follow_redirects=True, proxy=proxy, verify=verify) as client:
        response = await client.get(source, headers={"User-Agent": "Mozilla/5.0 AniTrack/0.1"})
        response.raise_for_status()
        data = response.content
    if not data:
        raise RuntimeError("torrent 元数据为空")
    if not data.startswith(b"d"):
        content_type = response.headers.get("content-type", "")
        raise RuntimeError(f"下载链接未返回 torrent 元数据: content-type={content_type or '-'}")
    return data


def _file_path(task: dict[str, Any]) -> str:
    files = task.get("files") if isinstance(task.get("files"), list) else []
    for item in files:
        path = str(item.get("path") or "").strip()
        if path:
            return path
    return ""


def _int_value(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _task_item(task: dict[str, Any]) -> dict[str, Any]:
    gid = str(task.get("gid") or "")
    status = str(task.get("status") or "")
    path = _file_path(task)
    completed = _int_value(task.get("completedLength"))
    total = _int_value(task.get("totalLength"))
    phase = {
        "complete": "PHASE_TYPE_COMPLETE",
        "error": "PHASE_TYPE_ERROR",
        "removed": "PHASE_TYPE_ERROR",
    }.get(status, "PHASE_TYPE_RUNNING")
    return {
        "id": gid,
        "phase": phase,
        "file_id": path,
        "reference_resource": {"id": path},
        "name": Path(path).name if path else gid,
        "remote_path": path,
        "progress": completed / total if total > 0 else 0,
        "message": task.get("errorMessage") or status,
        "raw": task,
    }


async def submit(settings: dict[str, str], source: str, target_dir: str, name: str = "") -> dict[str, Any]:
    Path(target_dir).mkdir(parents=True, exist_ok=True)
    if _looks_like_torrent_url(source):
        options = _download_options(settings, target_dir)
        log("info", f"aria2 torrent 元数据预取: source={source[:160]} proxy={'yes' if _proxy_url(settings) else 'no'}")
        torrent_data = await _fetch_torrent_bytes(settings, source)
        encoded = base64.b64encode(torrent_data).decode("ascii")
        gid = await _rpc(settings, "aria2.addTorrent", [encoded, [], options])
    else:
        options = _download_options(settings, target_dir, name)
        gid = await _rpc(settings, "aria2.addUri", [[source], options])
    return {"task_id": str(gid or ""), "id": str(gid or "")}


async def list_tasks(settings: dict[str, str]) -> list[dict[str, Any]]:
    keys = ["gid", "status", "files", "errorMessage", "completedLength", "totalLength", "downloadSpeed"]
    active = await _rpc(settings, "aria2.tellActive", [keys]) or []
    waiting = await _rpc(settings, "aria2.tellWaiting", [0, 100, keys]) or []
    stopped = await _rpc(settings, "aria2.tellStopped", [0, 100, keys]) or []
    rows = [item for item in [*active, *waiting, *stopped] if isinstance(item, dict)]
    return [_task_item(item) for item in rows]


async def list_files(settings: dict[str, str], root_path: str, recursive: bool = True) -> list[dict[str, Any]]:
    root = Path(root_path)
    if not root.exists():
        return []
    files = root.rglob("*") if recursive else root.glob("*")
    result: list[dict[str, Any]] = []
    for item in sorted(files, key=lambda value: str(value).lower()):
        result.append(
            {
                "id": str(item),
                "file_id": str(item),
                "name": item.name,
                "remote_path": str(item),
                "size": item.stat().st_size if item.is_file() else 0,
                "is_dir": item.is_dir(),
            }
        )
    return result
