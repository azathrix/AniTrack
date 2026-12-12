import asyncio
from unittest.mock import AsyncMock

import pytest
import httpx
from sqlalchemy import select

from app import db, jobs
from app.models import DownloadTask, Job, Rule
from app.schemas import DownloadInput, WebsiteInput
from app.security import encrypt
from app.transfers import download_http, enqueue_download
from app.websites import availability


def failed_video(media_fixture, *, cleaned=False):
    partial = media_fixture["root"] / "old.part.mp4"
    partial.write_bytes(b"old partial contents")
    with db.session() as session:
        task = DownloadTask(title="失败的第二集", uri="https://old.example/2.mp4", resource_key="failed-video",
            work_id=media_fixture["work_id"], library_id=media_fixture["library_id"], season=1, episode=2,
            state="failed", progress=0.4, cleaned_at="2026-01-01" if cleaned else None, error="expired",
            details={"builtin": True, "origin": "resource", "resource_type": "http",
                "local_path": str(partial.with_name("old.mp4")), "http_resume": {"etag": "old"},
                "headers_secret": encrypt({}), "source_selection": {"source": "https://old.example/show"}})
        session.add(task)
        session.flush()
        return task.id, partial


def test_partial_download_can_change_source_and_retry_without_losing_old_bytes(client, media_fixture):
    identity, partial = failed_video(media_fixture)
    url = f"/api/v1/downloads/{identity}"
    previous = client.get(url).json()
    response = client.put(url, json={**previous, "uri": "https://new.example/2.mp4"})
    assert response.status_code == 200, response.text
    with db.session() as session:
        task = session.get(DownloadTask, identity)
        assert task.progress == 0 and task.details["builtin"]
        assert "local_path" not in task.details and "http_resume" not in task.details
        assert "source_selection" not in task.details and task.details["attempt_id"] != identity
        assert task.details["attempt_history"][0]["uri"] == "https://old.example/2.mp4"
    assert partial.read_bytes() == b"old partial contents"
    assert client.post(url + "/action", json={"action": "retry"}).status_code == 200
    assert len(client.get("/api/v1/downloads").json()) == 1


async def test_changed_source_downloads_into_a_new_file(client, media_fixture, monkeypatch):
    from pathlib import Path
    from app.db import set_setting
    identity, partial = failed_video(media_fixture)
    value = client.get(f"/api/v1/downloads/{identity}").json()
    response = client.put(f"/api/v1/downloads/{identity}", json={**value, "uri": "https://new.example/video.mp4"})
    assert response.status_code == 200
    with db.session() as session:
        set_setting(session, "storage", {"download_path": str(media_fixture["root"])})
    requests = []
    def serve(request):
        requests.append(request)
        return httpx.Response(200, content=b"new video contents")
    monkeypatch.setattr("app.http_download.client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    monkeypatch.setattr("app.transfers.shutil.which", lambda _: "fixture")
    monkeypatch.setattr("app.transfers.probe", AsyncMock(return_value={"streams": [{"codec_type": "video"}]}))
    register = AsyncMock()
    monkeypatch.setattr("app.transfers.register_completed", register)
    result = await download_http(identity, "https://new.example/video.mp4", {}, lambda *_: None)
    assert Path(result["path"]).read_bytes() == b"new video contents"
    assert partial.read_bytes() == b"old partial contents"
    assert all("range" not in request.headers for request in requests)
    register.assert_awaited_once()


@pytest.mark.parametrize("cleaned", [False, True])
def test_explicit_completion_recovers_failed_record_but_subscription_does_not(client, media_fixture, cleaned):
    identity, partial = failed_video(media_fixture, cleaned=cleaned)
    data = DownloadInput(work_id=media_fixture["work_id"], library_id=media_fixture["library_id"],
        uri="https://replacement.example/2.mp4", season=1, episode=2, builtin=True, origin="subscription")
    with db.session() as session:
        task, created = enqueue_download(session, data)
        assert not created and task.id == identity and task.state == "failed"
        assert bool(task.cleaned_at) == cleaned
        task, created = enqueue_download(session, data.model_copy(update={"origin": "resource"}), recover=True)
        assert created and task.id == identity and task.state == "queued" and task.cleaned_at is None
        assert task.uri == data.uri and task.details["attempt_history"]
        duplicate, created = enqueue_download(session, data, recover=True)
        assert not created and duplicate.id == task.id
        assert len(list(session.scalars(select(Job).where(Job.kind == "download")))) == 1
    assert partial.exists()


def test_completion_preview_allows_recovery_but_never_replaces_success(client, media_fixture):
    identity, _ = failed_video(media_fixture, cleaned=True)
    with db.session() as session:
        rule = Rule(name="source", document={})
        session.add(rule)
        session.flush()
        data = WebsiteInput(work_id=media_fixture["work_id"], library_id=media_fixture["library_id"],
            season=1, rule_id=rule.id, source="https://example.org/show")
        entries = [{"id": "1", "state": "missing", "episode": 2}]
        assert availability(session, data, entries)[0]["state"] == "failed"
        assert availability(session, data, entries, recover=True)[0]["state"] == "missing"
        task = session.get(DownloadTask, identity)
        task.state, task.progress = "archived", 1
        assert availability(session, data, entries, recover=True)[0]["state"] == "archived"
        candidate = DownloadInput(work_id=data.work_id, library_id=data.library_id, uri=task.uri,
            season=1, episode=2, builtin=True, origin="resource")
        returned, created = enqueue_download(session, candidate, recover=True)
        assert not created and returned.cleaned_at


async def test_worker_reserves_search_sync_and_subscription_slots(client, monkeypatch):
    started = []
    gate = asyncio.Event()

    async def hold(identity):
        with db.session() as session:
            started.append(session.get(Job, identity).kind)
        await gate.wait()

    monkeypatch.setattr(jobs, "run_job", hold)
    monkeypatch.setattr(jobs, "schedule", lambda: None)
    monkeypatch.setattr("app.upscale.reconcile_remote_tasks", AsyncMock())
    with db.session() as session:
        kinds = ["download"] * 4 + ["upscale"] * 2 + ["organize", "archive", "scan",
            "resource_search", "sync_downloads", "subscription"]
        for index, kind in enumerate(kinds):
            session.add(Job(kind=kind, payload={"task_id": str(index)},
                created_at=f"2026-01-01T00:00:{index:02d}+00:00"))
    worker = asyncio.create_task(jobs.worker())
    try:
        async with asyncio.timeout(5):
            while "subscription" not in started:
                await asyncio.sleep(0.01)
        assert started.count("download") == 2 and started.count("upscale") == 1
        assert sum(kind in {"scan", "archive", "organize"} for kind in started) == 1
        assert "resource_search" in started and "sync_downloads" in started
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        # Simulate a restart: previously running work is recovered once.
        started.clear()
        worker = asyncio.create_task(jobs.worker())
        async with asyncio.timeout(5):
            while "resource_search" not in started:
                await asyncio.sleep(0.01)
        assert started.count("resource_search") == 1
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
