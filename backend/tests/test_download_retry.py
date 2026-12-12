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
    # Disabling delayed recovery retains the original bounded retry contract.
    with session() as db:
        set_setting(db, "transfer", {"auto_recover": False})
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

@pytest.mark.parametrize("status", [429, 503])
async def test_delayed_recovery_keeps_job_and_releases_slot(transfer, monkeypatch, status):
    from app.jobs import recover_download_jobs
    from datetime import datetime, timezone
    identity, job_id, _ = transfer
    serve_with(monkeypatch, lambda req: httpx.Response(status, headers={"Retry-After": "180"}))
    await run_job(job_id)
    recover_download_jobs()
    with session() as db:
        job = db.get(Job, job_id)
        task = db.get(DownloadTask, identity)
        assert task.state == job.state == "queued"
        assert job.payload["retry_at"] == task.details["retry_at"]
        assert (datetime.fromisoformat(job.payload["retry_at"]) - datetime.now(timezone.utc)).total_seconds() > 175
        assert str(status) in task.details["phase"]
    serve_with(monkeypatch, lambda req: httpx.Response(200, content=BODY))
    await run_job(job_id)
    assert snapshot(identity).state == "completed" and not snapshot(identity).details["retry_at"]


@pytest.mark.parametrize("ignore", [False, True])
async def test_parallel_ranges_and_sequential_fallback(transfer, monkeypatch, ignore):
    identity, job_id, root = transfer
    media = b"".join(bytes([i]) * 1048576 for i in range(9))
    headers = {"ETag": '"stable"', "accept-ranges": "bytes"}
    active = peak = 0

    async def serve(request):
        nonlocal active, peak
        if "range" not in request.headers:
            return httpx.Response(200, headers=headers, content=media)
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0.01)
        active -= 1
        if ignore:
            return httpx.Response(200, headers=headers, content=media)
        assert request.headers["if-range"] == '"stable"'
        first, last = map(int, request.headers["range"][6:].split("-"))
        return httpx.Response(206, headers={**headers, "content-range": f"bytes {first}-{last}/{len(media)}"},
            content=media[first:last+1])

    serve_with(monkeypatch, serve)
    await run_job(job_id)
    assert snapshot(identity).state == "completed", snapshot(identity).error
    assert 2 <= peak <= 6
    assert (root / f"{identity}.mp4").read_bytes() == media


async def test_progress_renews_retry_budget(transfer, monkeypatch):
    identity, job_id, root = transfer
    calls = 0
    media = BODY * 2

    def serve(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, headers={"Content-Length": str(len(media))}, content=media[:calls*len(PREFIX)])

    serve_with(monkeypatch, serve)
    await run_job(job_id)
    assert calls == 8 and snapshot(identity).state == "completed"
    assert (root / f"{identity}.mp4").read_bytes() == media


@pytest.mark.parametrize("changed", [False, True])
async def test_only_switch_to_verified_episode(media_fixture, monkeypatch, changed):
    from app.models import Subscription
    from app.schemas import WebsiteInput
    from app.websites import switch_download_source
    target = dict(work_id=media_fixture["work_id"], library_id=media_fixture["library_id"], season=1)
    primary = dict(source="https://one.test", rule_id="one", road=0)
    backup = WebsiteInput(**target, source="https://two.test", rule_id="two").model_dump()
    anchor = {"episode": 2, "url": "https://two.test/2"}
    with session() as db:
        sub = Subscription(**target, binding=primary, kind="kazumi", baseline=1)
        task = DownloadTask(**target, title="第二集", episode=2, uri="https://one.test/2", resource_key="orig",
            details={"builtin": True, "source_selection": primary, "rule_id": "one", "local_path": "old"})
        db.add_all([sub, task])
        db.flush()
        identity = task.id
        set_setting(db, "backup_source:"+sub.id, {"primary": primary, "source": backup, "anchors": [anchor]})
    monkeypatch.setattr("app.websites.alternatives", lambda *_: [backup])
    monkeypatch.setattr("app.websites.website_snapshot", AsyncMock(return_value={"road_name": "线路",
        "entries": [{**anchor, "episode": 3 if changed else 2, "state": "missing", "title": "第二集"}]}))
    assert await switch_download_source(identity, "断线") == (not changed)
    task = snapshot(identity)
    if changed:
        assert task.uri == "https://one.test/2"
    else:
        assert task.uri == anchor["url"] and task.details["attempt_history"][0]["local_path"] == "old"
        assert task.details["attempt_id"] != identity and "local_path" not in task.details


@pytest.mark.parametrize("limited", [True, False])
async def test_fragment_backfill_and_throttle(transfer, monkeypatch, limited):
    from app.hls_download import prepare_hls
    from app.transfers import _download_with_retries
    identity, _, root = transfer
    with session() as db:
        set_setting(db, "transfer", {"playback_first": False})
    manifest = "#EXTM3U\n#EXT-X-TARGETDURATION:1\n" + "".join(
        f"#EXTINF:1,\n{i}.ts\n" for i in range(20)) + "#EXT-X-ENDLIST\n"
    requests, peaks = [], []
    active = 0

    async def serve(request):
        nonlocal active
        path = request.url.path
        if path.endswith("m3u8"):
            peaks.append(0)
            return httpx.Response(200, text=manifest)
        requests.append(path)
        active += 1
        peaks[-1] = max(active, peaks[-1])
        await asyncio.sleep(0.002)
        active -= 1
        if path == "/0.ts" and len(peaks) == 1:
            if limited:
                return httpx.Response(429)
            raise httpx.ReadTimeout("stalled")
        return httpx.Response(200, content=b"part")

    async def dispatch(*args, **kwargs):
        return await prepare_hls("https://media.test/list.m3u8", {}, root, lambda *_: None)

    serve_with(monkeypatch, serve, "hls_download")
    monkeypatch.setattr("app.transfers._dispatch_download", dispatch)
    assert (await _download_with_retries(identity, lambda *_: None)).exists()
    assert len(requests) == 21 and requests.count("/0.ts") == 2
    if limited:
        assert peaks == [2, 3]
    else:
        assert requests[-1] == "/0.ts" and peaks == [6, 1]


def test_transfer_settings_validate_and_merge(client):
    url = "/api/v1/settings/transfer"
    assert client.put(url, json={"connections": 13}).status_code == 400
    assert client.put(url, json={"connections": 3}).is_success
    assert client.put(url, json={"cache_mb": 0}).is_success
    settings = client.get("/api/v1/settings").json()["transfer"]
    assert settings["connections"] == 3 and settings["cache_mb"] == 0
