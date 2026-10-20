import asyncio
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app.db import session, set_setting
from app.hls_download import prepare_hls
from app.http_download import fetch_video
from app.jobs import recover_download_jobs, run_job
from app.models import DownloadTask, Job, MediaFile
from app.schemas import DownloadInput
from app.transfers import enqueue_download


class SlowBytes(httpx.AsyncByteStream):
    def __init__(self, body, delay=0.01, chunk=65536):
        self.body, self.delay, self.chunk = body, delay, chunk

    async def __aiter__(self):
        for offset in range(0, len(self.body), self.chunk):
            await asyncio.sleep(self.delay)
            yield self.body[offset:offset + self.chunk]


async def until(predicate):
    async with asyncio.timeout(15):
        while not predicate():
            await asyncio.sleep(0.02)


def task_snapshot(identity):
    with session() as db:
        return db.get(DownloadTask, identity)


def create_task(environment, **options):
    root = environment / "media" / "downloads"
    root.mkdir(exist_ok=True)
    with session() as db:
        set_setting(db, "storage", {"download_path": str(root)})
        task, _ = enqueue_download(db, DownloadInput(uri="https://media.test/video.mp4", builtin=True, **options))
        job = db.scalar(select(Job).where(Job.kind == "download", Job.payload["task_id"].as_string() == task.id))
        return task.id, job.id, root


def control(client, identity, action):
    response = client.post(f"/api/v1/downloads/{identity}/action", json={"action": action})
    assert response.status_code == 200, response.text


def test_queued_pause_restart_resume_and_cancel(client, environment):
    identity, job_id, _ = create_task(environment)
    control(client, identity, "pause")
    with session() as db:
        assert db.get(Job, job_id).state == "paused"
    recover_download_jobs()
    assert task_snapshot(identity).state == "paused"
    assert client.get(f"/api/v1/downloads/{identity}").json()["actions"] == ["resume", "cancel"]
    control(client, identity, "resume")
    with session() as db:
        assert db.get(Job, job_id).state == "queued"
        assert len(list(db.scalars(select(Job).where(Job.kind == "download")))) == 1
    control(client, identity, "pause")
    control(client, identity, "cancel")
    with session() as db:
        assert db.get(Job, job_id).state == "cancelled"
    assert client.post(f"/api/v1/downloads/{identity}/cleanup").status_code == 200


@pytest.mark.parametrize("state,expected", [("pausing", "paused"), ("paused", "paused"), ("downloading", "queued"), ("cancelled", "cancelled")])
def test_restart_recovers_persistent_controls(client, environment, state, expected):
    identity, job_id, _ = create_task(environment)
    with session() as db:
        db.get(DownloadTask, identity).state = state
        db.get(Job, job_id).state = "running"
    recover_download_jobs()
    with session() as db:
        assert db.get(DownloadTask, identity).state == expected
        assert db.get(Job, job_id).state == expected


async def test_http_pause_resumes_bytes_and_archives_once(client, environment, media_fixture, monkeypatch):
    body = bytes(range(256)) * 32768
    requests = []
    resolutions = []
    async def resolve(uri, headers):
        resolutions.append(uri)
        return {"url": f"https://media.test/video.mp4?token={len(resolutions)}", "headers": headers, "type": "http"}
    def serve(request):
        requests.append(request)
        assert request.headers["referer"] == "https://source.test/"
        start = int(request.headers.get("range", "bytes=0-").split("=")[1].rstrip("-"))
        headers = {"ETag": '"fixture"', "Content-Length": str(len(body) - start)}
        if "range" in request.headers:
            headers["Content-Range"] = f"bytes {start}-{len(body) - 1}/{len(body)}"
        return httpx.Response(206 if "range" in request.headers else 200, headers=headers, stream=SlowBytes(body[start:]))
    monkeypatch.setattr("app.http_download.client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    monkeypatch.setattr("app.transfers.resolve_media", resolve)
    monkeypatch.setattr("app.transfers.shutil.which", lambda _: "fixture")
    monkeypatch.setattr("app.transfers.probe", AsyncMock(return_value={"streams": [{"codec_type": "video"}]}))
    identity, job_id, root = create_task(environment, work_id=media_fixture["work_id"], library_id=media_fixture["library_id"],
        season=1, episode=2, origin="resource", resource_type="page", headers={"Referer": "https://source.test/"})
    attempt = asyncio.create_task(run_job(job_id))
    await until(lambda: task_snapshot(identity).details.get("received_bytes", 0) >= 524288)
    control(client, identity, "pause")
    await asyncio.wait_for(attempt, 5)
    paused = task_snapshot(identity)
    partial = root / f"{identity}.part.mp4"
    size = partial.stat().st_size
    assert paused.state == "paused" and paused.speed == 0 and 0 < size < len(body)
    assert paused.episode_key and not paused.details.get("file_ids")
    with session() as db:
        assert db.get(Job, job_id).state == "paused"
        assert not db.scalar(select(Job).where(Job.kind == "archive"))
    await asyncio.sleep(0.3)
    assert partial.stat().st_size == size
    recover_download_jobs()
    control(client, identity, "resume")
    await run_job(job_id)
    assert requests[1].headers["Range"] == f"bytes={size - 65536}-"
    assert requests[1].headers["If-Range"] == '"fixture"'
    assert len(resolutions) == 2 and requests[1].url.params["token"] == "2"
    assert (root / f"{identity}.mp4").read_bytes() == body
    with session() as db:
        task = db.get(DownloadTask, identity)
        assert task.state == "ready_to_archive"
        archives = list(db.scalars(select(Job).where(Job.kind == "archive")))
        assert len(archives) == 1
    await run_job(archives[0].id)
    with session() as db:
        task = db.get(DownloadTask, identity)
        assert task.state == "archived"
        assert len(task.details["file_ids"]) == 1
        file = db.get(MediaFile, task.details["file_ids"][0])
        assert Path(file.path).read_bytes() == body


@pytest.mark.parametrize("mode", ["range", "ignore-range", "no-validator", "changed", "bad-range", "truncated"])
async def test_http_resume_validates_responses(client, environment, monkeypatch, mode):
    body = b"prefix" * 40000 + b"suffix" * 40000
    path = environment / "media" / "test.part.mp4"
    path.write_bytes(body[:200000])
    checkpoint = {"etag": '"old"', "total": len(body)} if mode != "no-validator" else {}
    def serve(request):
        start = int(request.headers["Range"].split("=")[1].rstrip("-"))
        if mode in {"ignore-range", "no-validator"}:
            return httpx.Response(200, content=body)
        headers = {"Content-Range": f"bytes {start if mode != 'bad-range' else start + 1}-{len(body) - 1}/{len(body)}",
            "ETag": '"different"' if mode == "changed" else '"old"'}
        return httpx.Response(206, headers=headers, content=body[start:-100] if mode == "truncated" else body[start:])
    monkeypatch.setattr("app.http_download.client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    if mode in {"changed", "bad-range", "truncated"}:
        with pytest.raises(ValueError):
            await fetch_video("https://media.test/a.mp4", {}, path, checkpoint, lambda _: None, lambda *a, **k: None)
        assert path.read_bytes().startswith(body[:200000])
    else:
        await fetch_video("https://media.test/a.mp4", {}, path, checkpoint, lambda _: None, lambda *a, **k: None)
        assert path.read_bytes() == body


async def test_resolving_pause_stops_attempt_without_download(client, environment, monkeypatch):
    entered, stopped = asyncio.Event(), asyncio.Event()
    async def resolve(*_):
        entered.set()
        try:
            await asyncio.sleep(60)
        finally:
            stopped.set()
    monkeypatch.setattr("app.transfers.resolve_media", resolve)
    identity, job_id, root = create_task(environment, resource_type="page")
    attempt = asyncio.create_task(run_job(job_id))
    await entered.wait()
    control(client, identity, "pause")
    await asyncio.wait_for(attempt, 3)
    assert stopped.is_set() and task_snapshot(identity).state == "paused"
    assert not list(root.iterdir())


@pytest.mark.parametrize("pause_requested", [False, True])
async def test_shutdown_keeps_partial_and_does_not_resume_paused_task(client, environment, monkeypatch, pause_requested):
    body = b"v" * 4194304
    monkeypatch.setattr("app.http_download.client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, headers={"Content-Length": str(len(body)), "ETag": '"stable"'}, stream=SlowBytes(body, 0.03)))))
    monkeypatch.setattr("app.transfers.shutil.which", lambda _: "fixture")
    identity, job_id, root = create_task(environment)
    attempt = asyncio.create_task(run_job(job_id))
    await until(lambda: task_snapshot(identity).details.get("received_bytes", 0) >= 262144)
    if pause_requested:
        control(client, identity, "pause")
    attempt.cancel()
    with pytest.raises(asyncio.CancelledError):
        await attempt
    partial = root / f"{identity}.part.mp4"
    assert 0 < partial.stat().st_size < len(body)
    recover_download_jobs()
    with session() as db:
        expected = "paused" if pause_requested else "queued"
        assert db.get(DownloadTask, identity).state == expected
        assert db.get(Job, job_id).state == expected
    assert not (root / f"{identity}.mp4").exists()


def test_restart_does_not_redownload_archived_task(client, environment):
    identity, job_id, _ = create_task(environment)
    with session() as db:
        task = db.get(DownloadTask, identity)
        task.state, task.progress = "archived", 1
        db.get(Job, job_id).state = "running"
    recover_download_jobs()
    assert task_snapshot(identity).state == "archived"
    with session() as db:
        assert db.get(Job, job_id).state == "completed"


async def test_cancel_inflight_preserves_file_then_allows_cleanup(client, environment, monkeypatch):
    body = b"v" * 4194304
    monkeypatch.setattr("app.http_download.client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, headers={"Content-Length": str(len(body))}, stream=SlowBytes(body, 0.03)))))
    monkeypatch.setattr("app.transfers.shutil.which", lambda _: "fixture")
    identity, job_id, root = create_task(environment)
    attempt = asyncio.create_task(run_job(job_id))
    await until(lambda: task_snapshot(identity).details.get("received_bytes", 0) >= 262144)
    control(client, identity, "cancel")
    await asyncio.wait_for(attempt, 3)
    assert task_snapshot(identity).state == "cancelled"
    partial = root / f"{identity}.part.mp4"
    size = partial.stat().st_size
    assert client.post(f"/api/v1/downloads/{identity}/cleanup").status_code == 200
    assert partial.stat().st_size == size


def test_batch_skips_inapplicable_states(client, environment):
    identity, _, _ = create_task(environment)
    with session() as db:
        done = DownloadTask(title="已完成", state="completed", progress=1, uri="https://media.test/done.mp4", resource_key="done")
        db.add(done)
        db.flush()
        ids = [identity, done.id]
    response = client.post("/api/v1/downloads/batch", json={"ids": ids, "action": "pause"})
    assert response.status_code == 200
    assert response.json()["results"] == [{"id": identity, "ok": True}, {"id": done.id, "ok": True, "skipped": True}]
    assert task_snapshot(identity).state == "paused"
    assert task_snapshot(done.id).state == "completed"


@pytest.fixture(scope="session")
def hls_sample(tmp_path_factory):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("Real HLS verification requires FFmpeg and ffprobe on PATH")
    root = tmp_path_factory.mktemp("hls-pause")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24", "-f", "lavfi",
        "-i", "sine=frequency=440:sample_rate=44100", "-t", "8", "-c:v", "libx264", "-preset", "ultrafast", "-g", "24",
        "-c:a", "aac", "-hls_time", "1", "-hls_list_size", "0", "-hls_segment_filename", str(root / "part%02d.ts"),
        str(root / "index.m3u8")], check=True, timeout=30)
    return root


async def test_hls_pause_reuses_fragments_and_muxes_real_media(client, environment, hls_sample, monkeypatch):
    counts, headers_seen = Counter(), []
    def serve(request):
        name = request.url.path.rsplit("/", 1)[-1]
        counts[name] += 1
        headers_seen.append(request.headers.get("referer"))
        body = (hls_sample / name).read_bytes()
        return httpx.Response(200, headers={"Content-Length": str(len(body))}, stream=SlowBytes(body, 0.04, 8192))
    monkeypatch.setattr("app.hls_download.client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    identity, job_id, root = create_task(environment, resource_type="hls", headers={"Referer": "https://source.test/"})
    with session() as db:
        db.get(DownloadTask, identity).uri = "https://media.test/index.m3u8"
    attempt = asyncio.create_task(run_job(job_id))
    cache = root / f".anitrack-{identity}"
    await until(lambda: task_snapshot(identity).details.get("fragments_done", 0) >= 2)
    control(client, identity, "pause")
    await asyncio.wait_for(attempt, 5)
    assert task_snapshot(identity).state == "paused"
    complete = [path for path in cache.glob("*.ts")]
    assert 1 < len(complete) < 8
    control(client, identity, "resume")
    await run_job(job_id)
    task = task_snapshot(identity)
    assert task.state == "completed", task.error
    assert counts["part00.ts"] == 1 and counts["part01.ts"] == 1
    assert counts["index.m3u8"] == 2
    assert all(value == "https://source.test/" for value in headers_seen)
    assert not cache.exists()
    assert any(stream["codec_type"] == "audio" for stream in task.details["media_info"]["streams"])
    assert float(task.details["media_info"]["format"]["duration"]) >= 7.9


@pytest.mark.parametrize("variant", ["encrypted", "fmp4", "audio-rendition"])
async def test_hls_common_formats_with_real_ffmpeg(client, environment, hls_sample, monkeypatch, variant):
    root = environment / variant
    root.mkdir()
    base = ["ffmpeg", "-v", "error", "-i", str(hls_sample / "index.m3u8"), "-c", "copy", "-hls_time", "1", "-hls_list_size", "0"]
    if variant == "encrypted":
        (root / "key.bin").write_bytes(b"0123456789abcdef")
        key_info = root / "key-info.txt"
        key_info.write_text("key.bin\n" + str(root / "key.bin") + "\n", encoding="utf-8")
        base += ["-hls_key_info_file", str(key_info)]
    elif variant == "fmp4":
        base += ["-hls_segment_type", "fmp4", "-bsf:a", "aac_adtstoasc"]
    if variant == "audio-rendition":
        subprocess.run(base + ["-map", "0:v", str(root / "video.m3u8")], check=True, timeout=30)
        subprocess.run(base + ["-map", "0:a", str(root / "audio.m3u8")], check=True, timeout=30)
        (root / "index.m3u8").write_text('#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="Audio",DEFAULT=YES,URI="audio.m3u8"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=1000000,AUDIO="a"\nvideo.m3u8\n', encoding="utf-8")
    else:
        subprocess.run(base + [str(root / "index.m3u8")], cwd=root, check=True, timeout=30)
    def serve(request):
        return httpx.Response(200, content=(root / request.url.path.rsplit("/", 1)[-1]).read_bytes())
    monkeypatch.setattr("app.hls_download.client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    identity, job_id, _ = create_task(environment, resource_type="hls")
    with session() as db:
        db.get(DownloadTask, identity).uri = "https://media.test/index.m3u8"
    await run_job(job_id)
    task = task_snapshot(identity)
    assert task.state == "completed", task.error
    streams = task.details["media_info"]["streams"]
    assert {stream["codec_type"] for stream in streams} >= {"video", "audio"}
    assert float(task.details["media_info"]["format"]["duration"]) >= 7.9


async def test_pause_during_mux_stops_ffmpeg_and_keeps_complete_fragments(client, environment, hls_sample, monkeypatch):
    requests, processes = Counter(), []
    def serve(request):
        name = request.url.path.rsplit("/", 1)[-1]
        requests[name] += 1
        return httpx.Response(200, content=(hls_sample / name).read_bytes())
    monkeypatch.setattr("app.hls_download.client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    launch = asyncio.create_subprocess_exec
    async def slow_mux(*args, **kwargs):
        if args[0] == "ffmpeg" and not processes:
            args = list(args)
            args.insert(args.index("-i"), "-re")
        process = await launch(*args, **kwargs)
        if args[0] == "ffmpeg":
            processes.append(process)
        return process
    monkeypatch.setattr("app.transfers.asyncio.create_subprocess_exec", slow_mux)
    identity, job_id, root = create_task(environment, resource_type="hls")
    with session() as db:
        db.get(DownloadTask, identity).uri = "https://media.test/index.m3u8"
    attempt = asyncio.create_task(run_job(job_id))
    await until(lambda: bool(processes))
    control(client, identity, "pause")
    await asyncio.wait_for(attempt, 5)
    assert task_snapshot(identity).state == "paused"
    assert processes[0].returncode is not None
    assert len(list((root / f".anitrack-{identity}").glob("*.ts"))) == 8
    control(client, identity, "resume")
    await run_job(job_id)
    task = task_snapshot(identity)
    assert task.state == "completed", task.error
    assert all(count == 1 for name, count in requests.items() if name.endswith(".ts"))


async def test_hls_range_maps_keys_and_changed_playlist(client, environment, monkeypatch):
    playlist = ('#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:1\n'
        '#EXT-X-MAP:URI="init.mp4",BYTERANGE="4@0"\n'
        '#EXT-X-KEY:METHOD=AES-128,URI="key",IV=0x00000000000000000000000000000001\n'
        '#EXTINF:1,\n#EXT-X-BYTERANGE:4@0\nall.ts\n#EXTINF:1,\n#EXT-X-BYTERANGE:4\nall.ts\n#EXT-X-ENDLIST\n')
    ranges = []
    def serve(request):
        if request.url.path.endswith("m3u8"):
            return httpx.Response(200, text=playlist)
        if request.url.path.endswith("key"):
            return httpx.Response(200, content=b"k" * 16)
        ranges.append(request.headers["range"])
        start, end = map(int, re.findall(r"\d+", request.headers["range"]))
        return httpx.Response(206, headers={"Content-Range": f"bytes {start}-{end}/8"}, content=b"abcdefgh"[start:end + 1])
    monkeypatch.setattr("app.hls_download.client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    cache = environment / "media" / "hls"
    path = await prepare_hls("https://source.test/a.m3u8?token=1", {}, cache, lambda *a: None)
    output = path.read_text()
    assert "BYTERANGE" not in output and "https:" not in output and "IV=0x" in output
    assert ranges == ["bytes=0-3", "bytes=0-3", "bytes=4-7"]
    ranges.clear()
    await prepare_hls("https://source.test/a.m3u8?token=2", {}, cache, lambda *a: None)
    assert not ranges  # Complete fragments survive renewed signed playlist URLs.
    playlist = playlist.replace("#EXTINF:1,", "#EXTINF:2,")
    with pytest.raises(ValueError, match="列表已变化"):
        await prepare_hls("https://source.test/a.m3u8", {}, cache, lambda *a: None)


async def test_hls_master_selects_audio_and_rejects_live(client, environment, monkeypatch):
    files = {
        "master.m3u8": '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="default",DEFAULT=YES,URI="audio.m3u8"\n#EXT-X-STREAM-INF:BANDWIDTH=1\nlow.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=100,AUDIO="a"\nhigh.m3u8\n',
        "high.m3u8": '#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nvideo.ts\n#EXT-X-ENDLIST\n',
        "audio.m3u8": '#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\naudio.ts\n#EXT-X-ENDLIST\n',
        "video.ts": "video", "audio.ts": "audio"}
    requested = []
    def serve(request):
        name = request.url.path.rsplit("/", 1)[-1]
        requested.append(name)
        return httpx.Response(200, text=files[name])
    monkeypatch.setattr("app.hls_download.client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    cache = environment / "media" / "master"
    result = await prepare_hls("https://source.test/master.m3u8", {}, cache, lambda *a: None)
    assert "low.m3u8" not in requested and "audio.ts" in requested
    assert 'TYPE=AUDIO' in result.read_text()
    files["high.m3u8"] = files["high.m3u8"].replace("#EXT-X-ENDLIST\n", "")
    with pytest.raises(ValueError, match="直播"):
        await prepare_hls("https://source.test/master.m3u8", {}, cache, lambda *a: None)
