import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app.db import session, set_setting
from app.download_retry import retry_delay
from app.jobs import run_job
from app.models import DownloadTask, Job
from app.schemas import DownloadInput
from app.transfers import enqueue_download


BODY = bytes(range(256)) * 4096
PREFIX = BODY[:262144]


class Interrupted(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield PREFIX
        raise httpx.RemoteProtocolError("peer closed connection without sending complete message body")


@pytest.fixture
def transfer(client, environment, monkeypatch):
    root = environment / "media" / "downloads"
    root.mkdir()
    with session() as db:
        set_setting(db, "storage", {"download_path": str(root)})
        task, _ = enqueue_download(db, DownloadInput(uri="https://media.test/video.mp4", builtin=True))
        job = db.scalar(select(Job).where(Job.kind == "download", Job.payload["task_id"].as_string() == task.id))
        identity, job_id = task.id, job.id
    monkeypatch.setattr("app.transfers.shutil.which", lambda _: "fixture")
    monkeypatch.setattr("app.transfers.probe", AsyncMock(return_value={"streams": [{"codec_type": "video"}]}))
    monkeypatch.setattr("app.transfers.wait_to_retry", AsyncMock())
    return identity, job_id, root


def snapshot(identity):
    with session() as db:
        return db.get(DownloadTask, identity)


def serve_with(monkeypatch, handler, module="http_download"):
    monkeypatch.setattr(f"app.{module}.client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("mode", ["range", "ignore-range", "no-validator", "page", "short-body"])
async def test_interruption_resumes_verified_bytes(transfer, monkeypatch, mode):
    identity, job_id, root = transfer
    requests, waits = [], []
    resolve = AsyncMock(side_effect=lambda *_: {"url": f"https://media.test/video.mp4?token={len(requests)}",
        "headers": {"Referer": "https://source.test/"}, "type": "http"})
    monkeypatch.setattr("app.transfers.resolve_media", resolve)
    if mode == "page":
        with session() as db:
            db.get(DownloadTask, identity).details = {**db.get(DownloadTask, identity).details, "resource_type": "page"}

    def serve(request):
        requests.append(request)
        headers = {"Content-Length": str(len(BODY)), **({} if mode == "no-validator" else {"ETag": '"stable"'})}
        if len(requests) == 1:
            return httpx.Response(200, headers=headers, **({"content": PREFIX} if mode == "short-body" else {"stream": Interrupted()}))
        if mode in {"ignore-range", "no-validator"}:
            return httpx.Response(200, headers=headers, content=BODY)
        start = int(request.headers["range"].split("=")[1].rstrip("-"))
        return httpx.Response(206, headers={**headers, "Content-Length": str(len(BODY) - start),
            "Content-Range": f"bytes {start}-{len(BODY) - 1}/{len(BODY)}"}, content=BODY[start:])

    async def wait(delay):
        task = snapshot(identity)
        assert task.state == "downloading" and task.speed == 0 and task.eta is None
        assert task.details["retry_wait"] and "重连" in task.details["phase"]
        assert task.details["received_bytes"] == len(PREFIX)
        waits.append(delay)

    monkeypatch.setattr("app.transfers.wait_to_retry", wait)
    serve_with(monkeypatch, serve)
    await run_job(job_id)
    task = snapshot(identity)
    assert task.state == "completed", task.error
    assert waits == [2] and len(requests) == 2
    assert (root / f"{identity}.mp4").read_bytes() == BODY
    assert not (root / f"{identity}.part.mp4").exists()
    assert requests[1].headers["range"] == f"bytes={0 if mode == 'no-validator' else len(PREFIX) - 65536}-"
    assert not task.details["retry_wait"]
    if mode == "page":
        assert resolve.await_count == 2 and requests[1].url.params["token"] == "1"
        assert requests[1].headers["referer"] == "https://source.test/"
    with session() as db:
        assert len(list(db.scalars(select(Job).where(Job.kind == "download")))) == 1
        assert db.get(Job, job_id).state == "completed"


async def test_persistent_failure_stops_and_preserves_progress(transfer, monkeypatch):
    identity, job_id, root = transfer
    requests = []

    def serve(request):
        requests.append(request)
        if len(requests) > 1:
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(200, headers={"Content-Length": str(len(BODY)), "ETag": '"stable"'}, stream=Interrupted())

    serve_with(monkeypatch, serve)
    await run_job(job_id)
    task = snapshot(identity)
    assert len(requests) == 5
    assert task.state == "failed" and "已保留下载进度" in task.error
    assert task.details["received_bytes"] == len(PREFIX) and not task.details["retry_wait"]
    assert (root / f"{identity}.part.mp4").read_bytes() == PREFIX
    assert not (root / f"{identity}.mp4").exists()


@pytest.mark.parametrize("status", [400, 401, 403, 404, 408, 429, 500, 502, 503, 504])
async def test_http_status_recovery_is_selective(transfer, monkeypatch, status):
    identity, job_id, _ = transfer
    requests = []

    def serve(request):
        requests.append(request)
        return httpx.Response(status) if len(requests) == 1 else httpx.Response(200, content=BODY)

    serve_with(monkeypatch, serve)
    await run_job(job_id)
    retryable = status in {408, 429, 500, 502, 503, 504}
    assert len(requests) == (2 if retryable else 1)
    assert snapshot(identity).state == ("completed" if retryable else "failed")


@pytest.mark.parametrize("status", [401, 403])
async def test_expired_page_link_is_resolved_again(transfer, monkeypatch, status):
    identity, job_id, _ = transfer
    with session() as db:
        task = db.get(DownloadTask, identity)
        task.details = {**task.details, "resource_type": "page"}
    resolve = AsyncMock(side_effect=[{"url": f"https://media.test/video.mp4?token={i}", "headers": {}, "type": "http"} for i in (1, 2)])
    monkeypatch.setattr("app.transfers.resolve_media", resolve)
    serve_with(monkeypatch, lambda request: httpx.Response(status) if request.url.params["token"] == "1" else httpx.Response(200, content=BODY))
    await run_job(job_id)
    assert snapshot(identity).state == "completed" and resolve.await_count == 2


@pytest.mark.parametrize("action", ["pause", "cancel", "shutdown"])
async def test_backoff_remains_interruptible(transfer, client, monkeypatch, action):
    identity, job_id, _ = transfer
    entered, exited = asyncio.Event(), asyncio.Event()
    requests = []

    async def wait(_):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()

    def serve(request):
        requests.append(request)
        raise httpx.ConnectError("offline")

    serve_with(monkeypatch, serve)
    monkeypatch.setattr("app.transfers.wait_to_retry", wait)
    attempt = asyncio.create_task(run_job(job_id))
    await asyncio.wait_for(entered.wait(), 3)
    if action == "shutdown":
        attempt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await attempt
    else:
        assert client.post(f"/api/v1/downloads/{identity}/action", json={"action": action}).status_code == 200
        await asyncio.wait_for(attempt, 3)
        assert snapshot(identity).state == ("paused" if action == "pause" else "cancelled")
    assert exited.is_set() and len(requests) == 1 and not snapshot(identity).details["retry_wait"]


async def test_changed_content_stops_without_appending(transfer, monkeypatch):
    identity, job_id, root = transfer
    requests = []

    def serve(request):
        requests.append(request)
        headers = {"Content-Length": str(len(BODY)), "ETag": '"stable"' if len(requests) == 1 else '"changed"'}
        return httpx.Response(200, headers=headers, stream=Interrupted())

    serve_with(monkeypatch, serve)
    await run_job(job_id)
    task = snapshot(identity)
    assert len(requests) == 2 and task.state == "failed" and "内容已变化" in task.error
    assert (root / f"{identity}.part.mp4").read_bytes() == PREFIX


def test_retry_after_is_respected_and_bounded():
    def error(value):
        response = httpx.Response(429, headers={"Retry-After": value}, request=httpx.Request("GET", "https://media.test/"))
        return httpx.HTTPStatusError("limited", request=response.request, response=response)
    assert retry_delay(error("30"), 0) >= 30
    assert retry_delay(error("600"), 0) is None
    assert retry_delay(error("invalid"), 0) == 2
    assert retry_delay(error("30"), 4) is None


@pytest.mark.parametrize("failure", ["disconnect", "short-body", "timeout"])
async def test_hls_retry_reuses_complete_fragments(transfer, monkeypatch, failure):
    identity, job_id, root = transfer
    with session() as db:
        task = db.get(DownloadTask, identity)
        task.uri = "https://media.test/index.m3u8"
        task.details = {**task.details, "resource_type": "hls"}
    requests = []
    playlist = "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\na.ts\n#EXTINF:1,\nb.ts\n#EXT-X-ENDLIST\n"

    def serve(request):
        path = request.url.path
        requests.append(path)
        if path.endswith(".m3u8"):
            return httpx.Response(200, text=playlist)
        if path == "/b.ts" and requests.count(path) == 1:
            if failure == "timeout":
                raise httpx.ReadTimeout("timed out")
            return httpx.Response(200, headers={"Content-Length": str(len(BODY))},
                **({"content": PREFIX} if failure == "short-body" else {"stream": Interrupted()}))
        return httpx.Response(200, content=BODY)

    # Inspect the verified local playlist immediately before FFmpeg would run.
    async def mux(*args, **kwargs):
        cache = root / f".anitrack-{identity}"
        assert (cache / "000000.ts").read_bytes() == BODY
        assert (cache / "000001.ts").read_bytes() == BODY
        assert (cache / "playlist-0.m3u8").is_file()
        (root / f"{identity}.part.mkv").write_bytes(b"muxed")
        class Process:
            returncode = 0
            async def communicate(self):
                return b"", b""
        return Process()

    monkeypatch.setattr("app.transfers.asyncio.create_subprocess_exec", mux)
    serve_with(monkeypatch, serve, "hls_download")
    await run_job(job_id)
    assert snapshot(identity).state == "completed", snapshot(identity).error
    assert requests.count("/a.ts") == 1 and requests.count("/b.ts") == 2
    assert requests.count("/index.m3u8") == 2


async def test_real_http_disconnect_is_resumed(transfer, monkeypatch):
    identity, job_id, root = transfer
    requests, errors = [], []

    async def serve(reader, writer):
        try:
            headers = (await reader.readuntil(b"\r\n\r\n")).decode()
            requests.append(headers)
            start = len(PREFIX) - 65536
            if len(requests) == 1:
                writer.write(f'HTTP/1.1 200 OK\r\nContent-Length: {len(BODY)}\r\nETag: "stable"\r\nConnection: close\r\n\r\n'.encode() + PREFIX)
            else:
                writer.write((f'HTTP/1.1 206 Partial Content\r\nContent-Length: {len(BODY) - start}\r\n'
                    f'Content-Range: bytes {start}-{len(BODY) - 1}/{len(BODY)}\r\nETag: "stable"\r\nConnection: close\r\n\r\n').encode() + BODY[start:])
            await writer.drain()
        except Exception as exc:
            errors.append(exc)
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        with session() as db:
            db.get(DownloadTask, identity).uri = f"http://127.0.0.1:{port}/video.mp4"
        monkeypatch.setattr("app.http_download.client", lambda: httpx.AsyncClient(trust_env=False))
        await run_job(job_id)
    assert not errors and len(requests) == 2
    assert f"Range: bytes={len(PREFIX) - 65536}-" in requests[1]
    assert snapshot(identity).state == "completed", snapshot(identity).error
    assert (root / f"{identity}.mp4").read_bytes() == BODY
