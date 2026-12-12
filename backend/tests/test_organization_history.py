from pathlib import Path

import pytest

from app.db import session
from app.jobs import enqueue, run_job
from app.models import DownloadTask, Job, MediaFile, OrganizationPlan
from app.organizer import make_plan


def history(client):
    response = client.get("/api/v1/organization/history")
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("kind", ["organize", "archive"])
async def test_completed_organization_history_cleanup_preserves_media_and_recovery(client, media_fixture, kind):
    f = media_fixture
    with session() as db:
        plan = make_plan(db, [f["file_id"]])
        payload = {"plan_id": plan.id}
        if kind == "archive":
            task = DownloadTask(title="自动归档", uri="https://test.invalid/video", resource_key="history-auto",
                state="ready_to_archive", details={"file_ids": [f["file_id"]]})
            db.add(task)
            db.flush()
            payload["task_id"] = task.id
        job = enqueue(db, kind, payload)
        identity, plan_id = job.id, plan.id
    await run_job(identity)
    records = history(client)
    assert len(records) == 1 and records[0]["completed_at"]
    assert records[0]["work_id"] == f["work_id"] and records[0]["episode"] == 1
    target = Path(records[0]["path"])
    content, metadata = target.read_bytes(), target.with_suffix(".nfo").read_bytes()
    body = {"ids": [records[0]["id"]]}
    assert client.post("/api/v1/organization/history/cleanup", json=body).json() == {"cleared": 1}
    assert client.post("/api/v1/organization/history/cleanup", json=body).json() == {"cleared": 0}
    assert history(client) == []
    assert client.get("/api/v1/files?review=true").json() == []
    assert target.read_bytes() == content and target.with_suffix(".nfo").read_bytes() == metadata
    with session() as db:
        assert db.get(MediaFile, f["file_id"]).state == "organized"
        assert db.get(OrganizationPlan, plan_id).entries[0]["status"] == "completed"
        assert db.get(Job, identity).state == "completed"
    await run_job(identity)
    assert history(client) == []


async def test_per_file_progress_and_partial_failure_history_survive_retry(client, media_fixture, monkeypatch):
    f = media_fixture
    source = f["source"].with_name("第二集.mkv")
    source.write_bytes(b"episode two")
    with session() as db:
        other = MediaFile(path=str(source), library_id=f["library_id"], work_id=f["work_id"], season=1, episode=2,
            size=source.stat().st_size, mtime=source.stat().st_mtime, state="matched")
        db.add(other)
        db.flush()
        other_id = other.id
        plan = make_plan(db, [f["file_id"], other_id])
        identity = enqueue(db, "organize", {"plan_id": plan.id}).id
        # A newer, unsubmitted preview must not hide the active job.
        make_plan(db, [f["file_id"]])
    rows = client.get("/api/v1/files?review=true").json()
    assert {row["attention_state"] for row in rows} == {"queued"}
    assert {row["organization_job"]["id"] for row in rows} == {identity}
    calls = 0

    async def artwork(*_):
        nonlocal calls
        calls += 1
        rows = {row["id"]: row for row in client.get("/api/v1/files?review=true").json()}
        if calls == 1:
            assert rows[f["file_id"]]["attention_state"] == "running"
            assert rows[other_id]["attention_state"] == "queued"
        if calls == 3:
            assert f["file_id"] not in rows
            assert rows[other_id]["attention_state"] == "running"
            completed = history(client)
            assert len(completed) == 1
            assert client.post("/api/v1/organization/history/cleanup", json={"ids": [completed[0]["id"]]}).status_code == 200
            raise OSError("图片源断开")

    monkeypatch.setattr("app.organizer.artwork", artwork)
    await run_job(identity)
    assert history(client) == []  # Cleanup survives later saves of the same plan.
    failed = client.get("/api/v1/files?review=true&status=failed").json()
    assert len(failed) == 1 and failed[0]["id"] == other_id
    assert failed[0]["organization_job"] == {"id": identity, "state": "failed"}
    assert "图片源断开" in failed[0]["attention_reason"]
    assert client.post(f"/api/v1/jobs/{identity}/retry").status_code == 200
    await run_job(identity)
    assert [entry["file_id"] for entry in history(client)] == [other_id]
    assert client.get("/api/v1/files?review=true").json() == []


def test_history_not_limited_to_latest_fifty_plans_and_invalid_cleanup_is_atomic(client, media_fixture):
    f = media_fixture
    with session() as db:
        for _ in range(55):
            db.add(OrganizationPlan(state="completed", entries=[{"file_id": f["file_id"], "work_id": f["work_id"],
                "target": str(f["source"]), "status": "completed", "season": 1, "episode": 1}]))
        pending = make_plan(db, [f["file_id"]])
        pending_record = f"{pending.id}:{f['file_id']}"
    records = history(client)
    assert len(records) == 55
    response = client.post("/api/v1/organization/history/cleanup", json={"ids": [records[0]["id"], pending_record]})
    assert response.status_code == 400 and len(history(client)) == 55
    assert client.post("/api/v1/organization/history/cleanup", json={"ids": []}).status_code == 422
    assert client.post("/api/v1/organization/history/cleanup", json={"ids": [r["id"] for r in records]}).json() == {"cleared": 55}
    assert history(client) == [] and f["source"].exists()


def test_failed_job_before_file_move_is_visible_and_cannot_retry_over_active_job(client, media_fixture):
    with session() as db:
        plan = make_plan(db, [media_fixture["file_id"]])
        job = Job(kind="archive", state="failed", message="下载器连接失败", payload={"plan_id": plan.id})
        db.add(job)
        db.flush()
        job_id = job.id
    row = client.get("/api/v1/files?review=true&status=failed").json()[0]
    assert row["attention_reason"] == "下载器连接失败"
    assert row["organization_job"]["id"] == job_id
    with session() as db:
        replacement = make_plan(db, [media_fixture["file_id"]])
        enqueue(db, "organize", {"plan_id": replacement.id})
    assert client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 400
    with session() as db:
        assert db.get(Job, job_id).state == "failed"


async def test_image_outage_does_not_block_organization(client, media_fixture, monkeypatch):
    from unittest.mock import AsyncMock
    from app.models import Work
    with session() as db:
        db.get(Work, media_fixture["work_id"]).poster = "https://image.test/poster.jpg"
        plan = make_plan(db, [media_fixture["file_id"]])
        identity = enqueue(db, "organize", {"plan_id": plan.id}).id
    monkeypatch.setattr("app.organizer.artwork", AsyncMock(side_effect=[OSError("offline"), None]))
    await run_job(identity)
    assert len(history(client)) == 1
    assert any(item["retry"] == plan.id for item in client.get("/api/v1/attention").json())
    monkeypatch.setattr("app.attention.artwork", AsyncMock())
    assert client.post(f"/api/v1/artwork/{plan.id}/retry").status_code == 200
    assert not any(item["retry"] == plan.id for item in client.get("/api/v1/attention").json())
