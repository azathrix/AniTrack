"""Standalone Windows client for the existing authenticated node API.

No GPU engine or service controller is imported here. Files are always saved as
new copies; persisted remote IDs let an interrupted client resume the same job.
"""
import base64
import copy
import ctypes
import hashlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

CHUNK = 1024 * 1024
ACTIVE = {"pending", "hashing", "uploading", "queued", "running", "downloading", "reconnecting", "cancelling"}
LABELS = {"pending": "待处理", "hashing": "校验原片", "uploading": "上传中", "queued": "服务端排队",
          "running": "超分中", "downloading": "下载结果", "reconnecting": "等待重连", "cancelling": "取消中",
          "completed": "已完成", "cancelled": "已取消", "error": "需要重试"}


class ClientError(Exception):
    pass


class RetryableError(ClientError):
    pass


class Interrupted(Exception):
    pass


class Cancelled(Exception):
    pass


def normalize_url(value):
    value = value.strip().rstrip("/")
    if "://" not in value:
        value = "http://" + value
    parts = urlsplit(value)
    try:
        valid_port = parts.port is None or 1 <= parts.port <= 65535
    except ValueError:
        valid_port = False
    if (parts.scheme not in {"http", "https"} or not parts.hostname or not valid_port
            or parts.username or parts.password or parts.query or parts.fragment):
        raise ClientError("请输入有效的服务地址，例如 http://192.168.31.146:8091")
    return value


def protect_token(value, decrypt=False):
    """DPAPI binds saved credentials to the current Windows user."""
    if not value:
        return ""
    if os.name != "nt":
        raise ClientError("此客户端的凭据存储需要 Windows")

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    data = base64.b64decode(value, validate=True) if decrypt else value.encode("utf-8")
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ClientError("无法读取 Windows 保存的令牌，请重新填写")
    try:
        result = ctypes.string_at(target.data, target.size)
        return result.decode("utf-8") if decrypt else base64.b64encode(result).decode("ascii")
    finally:
        kernel.LocalFree(target.data)


class NodeAPI:
    def __init__(self, url, token, transport=None):
        if not token.strip() or not token.isascii() or any(ord(c) < 32 for c in token):
            raise ClientError("请填写服务端的节点令牌")
        self.client = httpx.Client(base_url=normalize_url(url) + "/",
            headers={"Authorization": "Bearer " + token.strip()}, trust_env=False,
            follow_redirects=False, timeout=httpx.Timeout(10, connect=5, write=30), transport=transport)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.client.close()

    @staticmethod
    def check(response):
        if response.is_success:
            return
        if response.status_code == 401:
            raise ClientError("令牌不正确，请从服务端复制节点令牌")
        if response.status_code in {301, 302, 307, 308}:
            raise ClientError("服务返回了跳转，请填写节点的最终地址")
        try:
            message = str(response.json().get("detail", ""))[:500]
        except (ValueError, AttributeError):
            message = ""
        error = RetryableError if response.status_code >= 500 or response.status_code == 409 else ClientError
        raise error(message or f"服务返回 HTTP {response.status_code}")

    def json(self, method, path, **kwargs):
        response = self.client.request(method, path, **kwargs)
        self.check(response)
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise TypeError
            return data
        except (ValueError, TypeError):
            raise ClientError("地址不是超分节点接口，请使用服务端的节点端口（默认 8091），不是 8092 面板") from None

    def health(self):
        data = self.json("GET", "health")
        if not isinstance(data.get("ready"), bool):
            raise ClientError("地址不是兼容的超分节点，请检查地址和端口")
        if not data["ready"]:
            raise ClientError(data.get("error") or "服务端模型尚未就绪")
        return data

    def status(self, identity):
        response = self.client.get(f"tasks/{identity}")
        self.offset = int(response.headers.get("Upload-Offset", "0"))
        if response.status_code == 404:
            return None
        self.check(response)
        try:
            data = response.json()
        except ValueError:
            raise ClientError("节点返回了无效的任务状态") from None
        if not isinstance(data, dict) or data.get("state") not in {"queued", "running", "completed", "failed", "cancelled"}:
            raise ClientError("节点返回了无效的任务状态")
        return data

    def remove(self, identity):
        response = self.client.delete(f"tasks/{identity}")
        if response.status_code != 404:
            self.check(response)


class ClientQueue:
    def __init__(self, folder, api_factory=NodeAPI, poll_seconds=2, retry_seconds=5):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "client.json"
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.api_factory = api_factory
        self.poll_seconds = poll_seconds
        self.retry_seconds = retry_seconds
        self.active = None
        self.thread = None
        self.last_report = 0
        self.data = {"settings": {}, "jobs": []}
        if self.path.exists():
            self.data = json.loads(self.path.read_text("utf-8"))
            if not isinstance(self.data.get("jobs"), list) or not isinstance(self.data.get("settings"), dict):
                raise ClientError("客户端记录无法读取，请保留 client.json 后检查内容")
        for job in self.data["jobs"]:
            if job["state"] in ACTIVE or (job["state"] == "completed" and job.get("cleanup_pending")):
                job.update(state="pending", message="恢复上次任务")

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def save(self):
        with self.lock:
            temporary = self.path.with_suffix(".tmp")
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(self.data, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)

    def settings(self, **values):
        with self.lock:
            self.data["settings"].update(values)
            self.save()

    def update(self, job, **values):
        with self.lock:
            job.update(values)
            self.save()

    def report(self, job, state, progress, message):
        now = time.monotonic()
        if job["state"] != state or now - self.last_report >= 0.5 or progress == 1:
            self.last_report = now
            self.update(job, state=state, progress=progress, message=message)

    def add(self, paths, output, height, url, token):
        url = normalize_url(url)
        if height not in {720, 1080, 1440, 2160}:
            raise ClientError("请选择有效的目标分辨率")
        with self.api_factory(url, token):
            pass  # Validate credentials without doing network I/O on the UI thread.
        sources = [Path(path).resolve() for path in paths]
        if any(not p.is_file() or p.suffix.lower() not in {".mp4", ".mkv"} for p in sources):
            raise ClientError("请选择本地 MP4 或 MKV 视频")
        target = Path(output).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        protected = protect_token(token)
        added = []
        with self.lock:
            for source in sources:
                identity = uuid.uuid4().hex
                destination = target / f"{source.stem[:120]}.{height}p.{identity[:8]}{source.suffix.lower()}"
                job = {"id": identity, "remote_id": identity, "url": url, "token": protected,
                    "source": str(source), "destination": str(destination), "height": height,
                    "state": "pending", "progress": 0, "message": "等待提交", "cancel_requested": False,
                    "remote_started": False, "cleanup_pending": False}
                self.data["jobs"].append(job)
                added.append(identity)
            self.save()
        self.wake.set()
        return added

    def cancel(self, identities):
        with self.lock:
            for job in self.data["jobs"]:
                if job["id"] in identities and job["state"] not in {"completed", "cancelled"}:
                    job["cancel_requested"] = True
                    if job["id"] != self.active:
                        if not job["remote_started"]:
                            job.update(state="cancelled", message="已取消", progress=0)
                        else:
                            job.update(state="pending", message="等待取消")
            self.save()
        self.wake.set()

    def retry(self, identities, url=None, token=None):
        protected = protect_token(token) if token is not None else None
        with self.lock:
            for job in self.data["jobs"]:
                if job["id"] not in identities or job["id"] == self.active:
                    continue
                if protected is not None and job["url"] == url:
                    job["token"] = protected
                if job["state"] == "error" or (job["state"] == "completed" and job["cleanup_pending"]):
                    job.update(state="pending", message="等待重试", retry_failed=True)
                elif job["state"] == "cancelled":
                    job.update(state="pending", message="等待重新提交", cancel_requested=False,
                        remote_id=uuid.uuid4().hex, remote_started=False, source_hash="")
            self.save()
        self.wake.set()

    def clear_finished(self):
        with self.lock:
            self.data["jobs"] = [job for job in self.data["jobs"] if job["id"] == self.active
                or job["state"] not in {"completed", "cancelled"} or job["cleanup_pending"]]
            self.save()

    def start(self):
        self.thread = threading.Thread(target=self._worker, name="upscaler-client", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()

    def _check(self, job):
        if self.stop.is_set():
            raise Interrupted
        if job["cancel_requested"]:
            raise Cancelled

    def _wait(self, seconds):
        self.wake.wait(seconds)
        self.wake.clear()

    def _worker(self):
        while not self.stop.is_set():
            with self.lock:
                pending = [j for j in self.data["jobs"] if j["state"] == "pending"]
                # A disconnected node must not prevent cancellation of another owned task.
                pending.sort(key=lambda j: not j["cancel_requested"])
                job = pending[0] if pending else None
                self.active = job["id"] if job else None
            if job is None:
                self._wait(0.5)
                continue
            try:
                token = protect_token(job["token"], decrypt=True)
                with self.api_factory(job["url"], token) as api:
                    self._process(job, api)
            except Interrupted:
                break
            except (httpx.TransportError, RetryableError):
                self.update(job, state="reconnecting", message="连接中断，5 秒后重试；已提交的任务保留")
                self._wait(self.retry_seconds)
                self.update(job, state="pending")
                # Rotate this job so another server's queue can continue.
                with self.lock:
                    self.data["jobs"].remove(job)
                    self.data["jobs"].append(job)
            except Exception as exc:  # noqa: BLE001 - isolate failures to one file, keep the queue available
                self.update(job, state="error", message=str(exc) or type(exc).__name__)
            finally:
                self.active = None

    def _process(self, job, api):
        try:
            self._check(job)
            destination = Path(job["destination"])
            if job.get("result_hash") and destination.is_file():
                digest, size = self._hash(destination, job, "downloading", "检查已保存的结果")
                if digest != job["result_hash"] or size != job["result_size"]:
                    raise ClientError("输出文件已改变，未覆盖文件；请将原片作为新任务添加")
                return self._complete(job, api)
            state = api.status(job["remote_id"])
            if state and job.get("source_hash") and (state.get("source_hash"), state.get("height"), state.get("suffix")) != (
                    job["source_hash"], job["height"], Path(job["source"]).suffix.lower()):
                raise ClientError("远程任务参数不匹配，已停止以保护现有任务")
            if state and state["state"] == "cancelled":
                raise Cancelled
            if state and state["state"] == "failed":
                if not job.get("retry_failed"):
                    raise ClientError(state.get("error") or "服务端处理失败，修正后点击重试")
                api.remove(job["remote_id"])
                self.update(job, remote_id=uuid.uuid4().hex, remote_started=False, retry_failed=False)
                state = None
            if state is None:
                api.health()
                source = Path(job["source"])
                digest, size = self._hash(source, job, "hashing", "校验原片")
                self.update(job, source_hash=digest, remote_started=True, retry_failed=False)

                offset = getattr(api, "offset", 0)
                if not 0 <= offset < size:
                    offset = 0
                def content():
                    sent = offset
                    with source.open("rb") as handle:
                        handle.seek(offset)
                        while chunk := handle.read(CHUNK):
                            self._check(job)
                            sent += len(chunk)
                            self.report(job, "uploading", sent / max(size, 1), f"上传 {sent / CHUNK:.1f} / {size / CHUNK:.1f} MB")
                            yield chunk

                state = api.json("PUT", f"tasks/{job['remote_id']}/input", params={"height": job["height"],
                    "suffix": source.suffix.lower(), "sha256": digest, "client": "windows", "name": source.name[:255], "offset": offset},
                    content=content(), headers={"Content-Length": str(size-offset)})
            while True:
                self._check(job)
                if state["state"] == "completed":
                    return self._download(job, api, state)
                if state["state"] == "cancelled":
                    raise Cancelled
                if state["state"] == "failed":
                    raise ClientError(state.get("error") or "服务端处理失败，修正后点击重试")
                metrics = state.get("metrics") or {}
                message = state.get("message") or "等待服务端处理"
                if metrics.get("fps"):
                    message += f" · {metrics['fps']:.1f} fps"
                if metrics.get("eta_seconds") is not None:
                    message += f" · 剩余约 {max(1, round(metrics['eta_seconds'] / 60))} 分钟"
                self.report(job, state["state"], float(state.get("progress", 0)), message)
                self._wait(self.poll_seconds)
                self._check(job)
                state = api.status(job["remote_id"])
                if state is None:
                    raise ClientError("服务端任务已被移除，点击重试可重新上传")
        except Cancelled:
            target = Path(job["destination"])
            target.with_name(target.name + "." + job["id"] + ".part").unlink(missing_ok=True)
            self.update(job, state="cancelling", message="正在取消服务端任务")
            if job["remote_started"]:
                api.remove(job["remote_id"])
            self.update(job, state="cancelled", progress=0, message="已取消，原片保留", cleanup_pending=False)

    def _hash(self, path, job, stage, label):
        size = path.stat().st_size
        total = 0
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while chunk := handle.read(CHUNK):
                self._check(job)
                digest.update(chunk)
                total += len(chunk)
                self.report(job, stage, total / max(1, size), label)
        return digest.hexdigest(), total

    def _download(self, job, api, state):
        expected_hash, expected_size = state.get("sha256"), state.get("size")
        if not isinstance(expected_size, int) or expected_size <= 0 or not re.fullmatch(r"[a-f0-9]{64}", expected_hash or ""):
            raise ClientError("服务端未提供有效的结果校验信息")
        destination = Path(job["destination"])
        if destination.exists():
            raise ClientError("输出文件已存在，未覆盖；请重新添加任务并选择其他输出目录")
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + "." + job["id"] + ".part")
        self.update(job, result_hash=expected_hash, result_size=expected_size)
        total = temporary.stat().st_size if temporary.exists() else 0
        if total >= expected_size:
            total = 0
        digest = hashlib.sha256()
        keep = False
        try:
            with api.client.stream("GET", f"tasks/{job['remote_id']}/output",
                                   headers={"Range": f"bytes={total}-"} if total else {}) as response:
                if not response.is_success:
                    response.read()
                    api.check(response)
                if response.status_code != 206:
                    total = 0
                if total:
                    with temporary.open("rb") as previous:
                        while chunk := previous.read(CHUNK):
                            digest.update(chunk)
                with temporary.open("ab" if total else "wb") as output:
                    for chunk in response.iter_bytes(CHUNK):
                        self._check(job)
                        total += len(chunk)
                        if total > expected_size:
                            raise ClientError("结果大小与服务端记录不符，未保存文件")
                        output.write(chunk)
                        digest.update(chunk)
                        self.report(job, "downloading", total / expected_size,
                            f"下载 {total / CHUNK:.1f} / {expected_size / CHUNK:.1f} MB")
                    output.flush()
                    os.fsync(output.fileno())
            if total != expected_size or digest.hexdigest() != expected_hash:
                raise ClientError("结果传输校验失败，点击重试可重新下载")
            self._check(job)
            if os.name == "nt":
                os.rename(temporary, destination)  # Windows refuses to replace an existing file.
            else:
                os.link(temporary, destination)
                temporary.unlink()
            self._complete(job, api)
        except (httpx.TransportError, Interrupted):
            keep = True
            raise
        finally:
            if not keep:
                temporary.unlink(missing_ok=True)

    def _complete(self, job, api):
        # Persist the local success before deleting the only remote copy.
        self.update(job, state="completed", progress=1, message="已保存", cleanup_pending=True)
        try:
            api.remove(job["remote_id"])
        except (httpx.HTTPError, ClientError):
            self.update(job, message="已保存；服务端缓存清理失败，可点击重试")
        else:
            self.update(job, cleanup_pending=False)
