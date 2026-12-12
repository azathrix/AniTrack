import hashlib
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app import db, upscale
from app.models import Job, MediaFile


def information(height=540, duration=2, audio=True):
    return {"format": {"duration": str(duration)}, "streams": [
        {"codec_type": "video", "width": height * 16 // 9, "height": height},
        *([{"codec_type": "audio", "codec_name": "aac"}] if audio else [])]}


def prepare(client, media_fixture):
    assert client.put("/api/v1/upscale/settings", json={"url": "http://desktop:8091", "token": "test-token-should-not-be-returned", "automatic": True}).status_code == 200
    with db.session() as session:
        media = session.get(MediaFile, media_fixture["file_id"])
        media.state, media.media_info = "organized", information()
    return {"work_id": media_fixture["work_id"], "file_ids": [media_fixture["file_id"]]}


def test_settings_and_selection(client, media_fixture):
    data = prepare(client, media_fixture)
    settings = client.get("/api/v1/upscale/settings").json()
    assert settings["configured"] and "token" not in settings and "secrets" not in settings
    assert client.post("/api/v1/upscale/tasks", json={**data, "work_id": "wrong-work"}).status_code == 400
    first = client.post("/api/v1/upscale/tasks", json=data).json()
    assert len(first["job_ids"]) == 1
    assert client.post("/api/v1/upscale/tasks", json=data).json() == {"job_ids": [], "skipped": 1}
    identity = first["job_ids"][0]
    assert client.post(f"/api/v1/upscale/tasks/{identity}/cancel").status_code == 200
    assert client.get("/api/v1/upscale/tasks").json()[0]["state"] == "cancelled"
    with db.session() as session:
        session.get(MediaFile, data["file_ids"][0]).media_info = information(1080)
    assert client.post("/api/v1/upscale/tasks", json=data).json()["skipped"] == 1
    assert client.post("/api/v1/upscale/tasks", json={**data, "file_ids": []}).status_code == 422


@pytest.mark.parametrize("after", [information(720), information(1080, 1), information(1080, audio=False)])
def test_result_validation_preserves_streams(after):
    with pytest.raises(ValueError):
        upscale.validate_result(information(), after, 1080)


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["none", "source_changed", "bad_checksum", "missing_audio"])
async def test_roundtrip_is_verified_before_replace(client, media_fixture, monkeypatch, mutation):
    data = prepare(client, media_fixture)
    identity = client.post("/api/v1/upscale/tasks", json=data).json()["job_ids"][0]
    source = media_fixture["source"]
    original = source.read_bytes()
    output = b"enhanced-test-video"
    exists = False
    deleted = []
    async def handle(request):
        nonlocal exists
        if request.method == "PUT":
            assert await request.aread() == original
            exists = True
            return httpx.Response(200, json={})
        if request.method == "DELETE":
            deleted.append(True)
            return httpx.Response(200, json={})
        if request.url.path.endswith("/output"):
            if mutation == "source_changed":
                source.write_bytes(b"externally changed")
            return httpx.Response(200, content=output)
        return httpx.Response(200 if exists else 404, json={"state": "completed", "size": len(output),
            "source_hash": hashlib.sha256(original).hexdigest(),
            "sha256": "invalid" if mutation == "bad_checksum" else hashlib.sha256(output).hexdigest()})
    monkeypatch.setattr(upscale, "connection", lambda value: httpx.AsyncClient(base_url="http://desktop", transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(upscale, "probe", AsyncMock(side_effect=[information(), information(1080, audio=mutation != "missing_audio")]))
    if mutation == "none":
        result = await upscale.process(identity, lambda *_: None)
        assert result["height"] == 1080 and source.read_bytes() == output and deleted
        with db.session() as session:
            assert session.get(MediaFile, data["file_ids"][0]).media_info["streams"][0]["height"] == 1080
    else:
        with pytest.raises(ValueError):
            await upscale.process(identity, lambda *_: None)
        assert source.read_bytes() == (b"externally changed" if mutation == "source_changed" else original)
    assert not list(source.parent.glob("*.upscale-part*"))


@pytest.mark.asyncio
async def test_crash_after_replace_recovers_without_remote(client, media_fixture):
    data = prepare(client, media_fixture)
    identity = client.post("/api/v1/upscale/tasks", json=data).json()["job_ids"][0]
    with db.session() as session:
        session.get(Job, identity).result = {"replacement": {"sha256": upscale.digest(media_fixture["source"]), "info": information(1080)}}
    result = await upscale.process(identity, lambda *_: None)
    assert result["recovered"]


def test_matched_files_allowed_and_locked(client, media_fixture):
    data = prepare(client, media_fixture)
    with db.session() as session:
        session.get(MediaFile, data["file_ids"][0]).state = "matched"
    assert client.post("/api/v1/upscale/tasks", json=data).status_code == 200
    assert client.put(f"/api/v1/files/{data['file_ids'][0]}", json={"season": 2}).status_code == 400
    plan = client.post("/api/v1/organization/preview", json={"file_ids": data["file_ids"]}).json()
    assert client.post(f"/api/v1/organization/{plan['id']}/execute").status_code == 400
    with db.session() as session:
        assert session.scalar(select(Job).where(Job.kind == "upscale")) is not None


def test_draft_connection_does_not_save(client, media_fixture, monkeypatch):
    prepare(client, media_fixture)
    before = upscale.config()
    seen = []
    def connection(value):
        seen.append(value)
        return httpx.AsyncClient(base_url=value["url"], transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"ready": True, "engine": "test"})))
    monkeypatch.setattr(upscale, "connection", connection)
    assert client.post("/api/v1/upscale/test", json={"url": "http://other:8091", "token": "draft-only-token"}).status_code == 200
    assert seen[0]["url"] == "http://other:8091"
    assert upscale.config() == before
    assert client.post("/api/v1/upscale/test", json={"url": "http://other:8091"}).status_code == 400
    assert upscale.config() == before


@pytest.mark.parametrize("cancel_first", [True, False])
def test_cleanup_retains_original_and_history(client, media_fixture, cancel_first):
    data = prepare(client, media_fixture)
    identity = client.post("/api/v1/upscale/tasks", json=data).json()["job_ids"][0]
    assert client.post(f"/api/v1/upscale/tasks/{identity}/cleanup").status_code == 400
    with db.session() as session:
        session.get(Job, identity).state = "failed"
    original = media_fixture["source"].read_bytes()
    if cancel_first:
        assert client.post(f"/api/v1/upscale/tasks/{identity}/cancel").status_code == 200
        assert client.get("/api/v1/upscale/tasks").json()[0]["state"] == "cancelled"
    assert client.post(f"/api/v1/upscale/tasks/{identity}/cleanup").status_code == 200
    assert client.post(f"/api/v1/upscale/tasks/{identity}/cleanup").status_code == 200
    assert client.post(f"/api/v1/jobs/{identity}/retry").status_code == 400
    assert client.get("/api/v1/upscale/tasks").json() == []
    assert media_fixture["source"].read_bytes() == original
    with db.session() as session:
        assert session.get(Job, identity) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic,engine,expected", [(True, "http", 1), (True, "ffmpeg", 1), (True, "external", 0), (False, "http", 0)])
async def test_website_archive_queues_once(client, media_fixture, monkeypatch, automatic, engine, expected):
    from app import transfers
    from app.models import DownloadTask, OrganizationPlan
    prepare(client, media_fixture)
    with db.session() as session:
        value = db.get_setting(session, "upscale")
        db.set_setting(session, "upscale", {**value, "automatic": automatic})
        plan = OrganizationPlan(state="completed", entries=[])
        task = DownloadTask(title="网站下载", uri="https://example.org/video", resource_key="upscale-test",
            details={"engine": engine, "file_ids": [media_fixture["file_id"]]}, state="ready")
        session.add_all([plan, task])
        session.flush()
        task_id, plan_id = task.id, plan.id
        session.add(Job(kind="archive", state="running", payload={"task_id": task_id, "plan_id": plan_id}))
    monkeypatch.setattr(transfers, "execute_plan", AsyncMock(return_value={}))
    await transfers.archive_download(task_id, plan_id, lambda *_: None)
    await transfers.archive_download(task_id, plan_id, lambda *_: None)
    with db.session() as session:
        assert len(list(session.scalars(select(Job).where(Job.kind == "upscale")))) == expected


@pytest.mark.asyncio
async def test_offline_node_waits_for_reconnect_without_losing_file(client, media_fixture, monkeypatch):
    from app.jobs import run_job
    data = prepare(client, media_fixture)
    identity = client.post("/api/v1/upscale/tasks", json=data).json()["job_ids"][0]
    monkeypatch.setattr(upscale, "process", AsyncMock(side_effect=httpx.ConnectError("offline")))
    await run_job(identity)
    with db.session() as session:
        job = session.get(Job, identity)
        assert job.state == "queued" and job.payload["retry_at"] and "自动重连" in job.message
    assert media_fixture["source"].exists()
    assert client.post(f"/api/v1/upscale/tasks/{identity}/cancel").status_code == 200


@pytest.mark.asyncio
async def test_hidden_cancelled_job_cleanup_retries_and_checks_http_status(client, media_fixture, monkeypatch):
    data = prepare(client, media_fixture)
    identity = client.post("/api/v1/upscale/tasks", json=data).json()["job_ids"][0]
    assert client.post(f"/api/v1/upscale/tasks/{identity}/cancel").status_code == 200
    assert client.post(f"/api/v1/upscale/tasks/{identity}/cleanup").status_code == 200
    calls = []
    responses = [503, 200]
    def handle(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(responses.pop(0), json={})
    monkeypatch.setattr(upscale, "connection", lambda value: httpx.AsyncClient(
        base_url="http://desktop", transport=httpx.MockTransport(handle)))
    await upscale.reconcile_remote_tasks()
    with db.session() as session:
        job = session.get(Job, identity)
        assert not job.payload.get("remote_cleanup_done")
        assert job.payload["remote_cleanup_retry_at"]
    await upscale.reconcile_remote_tasks()
    assert len(calls) == 1  # Back off while offline; a failed HTTP response is not success.
    with db.session() as session:
        job = session.get(Job, identity)
        job.payload = {**job.payload, "remote_cleanup_retry_at": ""}
    await upscale.reconcile_remote_tasks()
    await upscale.reconcile_remote_tasks()
    assert calls == [("DELETE", f"/tasks/{identity}")] * 2
    with db.session() as session:
        assert session.get(Job, identity).payload["remote_cleanup_done"]
    assert media_fixture["source"].exists()


@pytest.mark.asyncio
async def test_reconcile_keeps_retryable_failures_and_uses_original_node(client, media_fixture, monkeypatch):
    data = prepare(client, media_fixture)
    identity = client.post("/api/v1/upscale/tasks", json=data).json()["job_ids"][0]
    seen = []
    def connection(value):
        seen.append(value["url"])
        return httpx.AsyncClient(base_url=value["url"], transport=httpx.MockTransport(lambda _: httpx.Response(404)))
    monkeypatch.setattr(upscale, "connection", connection)
    with db.session() as session:
        job = session.get(Job, identity)
        job.state = "failed"
        job.payload = {**job.payload, "remote_node": {"url": "http://original", "secrets": "encrypted"}}
    await upscale.reconcile_remote_tasks()
    assert not seen
    assert client.post(f"/api/v1/upscale/tasks/{identity}/cleanup").status_code == 200
    await upscale.reconcile_remote_tasks()
    assert seen == ["http://original"]


@pytest.mark.asyncio
async def test_node_side_cancel_is_acknowledged_without_upload_or_replace(client, media_fixture, monkeypatch):
    data = prepare(client, media_fixture)
    identity = client.post("/api/v1/upscale/tasks", json=data).json()["job_ids"][0]
    original = media_fixture["source"].read_bytes()
    calls = []
    def handle(request):
        calls.append(request.method)
        assert request.method in {"GET", "DELETE"}
        return httpx.Response(200, json={"state": "cancelled", "source_hash": hashlib.sha256(original).hexdigest()})
    monkeypatch.setattr(upscale, "connection", lambda value: httpx.AsyncClient(
        base_url="http://desktop", transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(upscale, "probe", AsyncMock(return_value=information()))
    assert await upscale.process(identity, lambda *_: None) == {"cancelled": True}
    assert calls[-1] == "DELETE"
    assert media_fixture["source"].read_bytes() == original


async def test_offline_preflight_policy_and_priority(client, media_fixture, monkeypatch):
    data = prepare(client, media_fixture)
    url = "/api/v1/upscale/policy/" + data["work_id"]
    policy = {"height": 720, "model": "realesrgan-x4plus-anime"}
    assert client.put(url, json=policy).status_code == 200
    assert client.get(url).json() == policy
    jid = client.post("/api/v1/upscale/tasks", json=data).json()["job_ids"][0]
    assert client.post(f"/api/v1/upscale/tasks/{jid}/priority").status_code == 200
    with db.session() as s:
        payload = s.get(Job, jid).payload
        assert payload["model"] == policy["model"] and payload["height"] == 720 and payload["priority"]
    def offline(request):
        raise httpx.ConnectError("offline")
    monkeypatch.setattr(upscale, "connection", lambda _: httpx.AsyncClient(
        base_url="http://desktop", transport=httpx.MockTransport(offline)))
    monkeypatch.setattr(upscale, "digest", lambda _: pytest.fail("offline jobs must not hash media"))
    with pytest.raises(httpx.ConnectError):
        await upscale.process(jid, lambda *_: None)


async def test_resume_transfer_and_expire_only_original(client, media_fixture, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.jobs import run_job
    from app.maintenance import prune_history
    data = prepare(client, media_fixture)
    client.put("/api/v1/upscale/settings", json={"url": "http://desktop:8091", "retention_days": 1})
    jid = client.post("/api/v1/upscale/tasks", json=data).json()["job_ids"][0]
    source = media_fixture["source"]
    original, output = source.read_bytes(), b"verified enhanced media"
    partial = source.with_name(f".{source.stem}.{jid}.upscale-part{source.suffix}")
    partial.write_bytes(output[:4])
    uploaded = []
    async def handle(req):
        if req.method == "PUT":
            assert req.url.params["offset"] == "2" and await req.aread() == original[2:]
            uploaded.append(True)
            return httpx.Response(200)
        if req.method == "DELETE":
            return httpx.Response(200)
        if req.url.path.endswith("/output"):
            assert req.headers["Range"] == "bytes=4-"
            return httpx.Response(206, content=output[4:])
        if not uploaded:
            return httpx.Response(404, headers={"Upload-Offset": "2"})
        return httpx.Response(200, json={"state": "completed", "size": len(output),
            "source_hash": hashlib.sha256(original).hexdigest(), "sha256": hashlib.sha256(output).hexdigest()})
    monkeypatch.setattr(upscale, "connection", lambda _: httpx.AsyncClient(
        base_url="http://desktop", transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(upscale, "probe", AsyncMock(side_effect=[information(), information(1080)]))
    await run_job(jid)
    backup = source.with_name(f".{jid}.original{source.suffix}")
    assert backup.read_bytes() == original and source.read_bytes() == output
    prune_history(datetime.now(timezone.utc) + timedelta(days=2))
    assert not backup.exists() and source.read_bytes() == output
