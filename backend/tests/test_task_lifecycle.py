from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.db import session, set_setting
from app.models import DownloadTask, Job, OrganizationPlan, Subscription
from app.websites import check_website
from test_discovery_workflows import chapters, website_fixture


@pytest.mark.parametrize("endpoint", ["action", "job", "cleanup"])
def test_cancelled_download_waits_for_running_attempt_to_stop(client, endpoint):
    with session() as db:
        task = DownloadTask(title="取消中", uri="https://cdn.test/video.mp4", resource_key="cancel-race",
                            state="cancelled", details={"builtin": True})
        db.add(task)
        db.flush()
        running = Job(kind="download", state="running", payload={"task_id": task.id})
        previous = Job(kind="download", state="failed", payload={"task_id": task.id})
        db.add_all([running, previous])
        db.flush()
        identity, old_job = task.id, previous.id
    url = f"/api/v1/jobs/{old_job}/retry" if endpoint == "job" else f"/api/v1/downloads/{identity}/{endpoint}"
    response = client.post(url, json={"action": "retry"})
    assert response.status_code == 400, response.text
    with session() as db:
        task = db.get(DownloadTask, identity)
        assert task.state == "cancelled" and task.cleaned_at is None
        assert not db.scalar(select(Job).where(Job.state == "queued"))
        db.get(Job, running.id).state = "completed"
    # Once the previous attempt has stopped, the same action must work.
    assert client.post(url, json={"action": "retry"}).status_code == 200
    with session() as db:
        task = db.get(DownloadTask, identity)
        if endpoint == "cleanup":
            assert task.cleaned_at
        else:
            assert task.state == "queued"
            assert len(list(db.scalars(select(Job).where(Job.state == "queued")))) == 1


def test_cleaned_download_settings_are_readonly(client):
    with session() as db:
        task = DownloadTask(title="旧任务", uri="https://cdn.test/video.mp4", resource_key="history",
                            state="failed", cleaned_at="2026-10-01T00:00:00+00:00")
        db.add(task)
        db.flush()
        identity = task.id
    response = client.put(f"/api/v1/downloads/{identity}", json={"uri": "https://cdn.test/other.mp4"})
    assert response.status_code == 400
    with session() as db:
        assert db.get(DownloadTask, identity).resource_key == "history"


def create_follow(client, data):
    body = {"kind": "kazumi", "work_id": data["work_id"], "library_id": data["library_id"], "season": 1,
            "binding": {k: v for k, v in data.items() if k not in {"work_id", "library_id", "season"}}}
    with patch("app.resources.KazumiProvider.chapters", new=AsyncMock(return_value=chapters(1, 2))):
        response = client.post("/api/v1/subscriptions", json=body)
        assert response.status_code == 200, response.text
        return response.json()


async def test_follow_ignores_old_snapshot_after_source_changes(client, media_fixture):
    data = website_fixture(media_fixture)
    follow = create_follow(client, data)

    async def change_during_request(*_):
        with session() as db:
            item = db.get(Subscription, follow["id"])
            item.binding = {**item.binding, "source": "https://site.test/show/new"}
            item.baseline = 10
            item.last_result = "已更换来源"
        return chapters(1, 2, 3)

    with patch("app.resources.KazumiProvider.chapters", new=change_during_request):
        assert (await check_website(follow["id"])).get("skipped")
    with session() as db:
        assert not db.scalar(select(DownloadTask))
        assert db.get(Subscription, follow["id"]).last_result == "已更换来源"


async def test_preview_of_final_episode_does_not_finish_follow(client, media_fixture):
    data = website_fixture(media_fixture)
    follow = create_follow(client, data)
    with session() as db:
        set_setting(db, "airing:" + data["work_id"], {"1": {"ended": True, "final_episode": 3}})
    snapshot = chapters(1, 2)
    snapshot[0]["episodes"].append({"title": "第3集预告", "url": "https://site.test/pv/3"})
    with patch("app.resources.KazumiProvider.chapters", new=AsyncMock(return_value=snapshot)):
        await check_website(follow["id"])
    with session() as db:
        assert db.get(Subscription, follow["id"]).enabled
        assert not db.scalar(select(DownloadTask))


@pytest.mark.parametrize("kind", ["organize", "archive", "upscale"])
def test_upscale_retry_respects_other_file_operations(client, media_fixture, kind):
    with session() as db:
        previous = Job(kind="upscale", state="failed", payload={"file_id": media_fixture["file_id"]})
        if kind == "upscale":
            payload = {"file_id": media_fixture["file_id"]}
        else:
            plan = OrganizationPlan(entries=[{"file_id": media_fixture["file_id"]}])
            db.add(plan)
            db.flush()
            payload = {"plan_id": plan.id}
        current = Job(kind=kind, state="running", payload=payload)
        db.add_all([previous, current])
        db.flush()
        identity, active_id = previous.id, current.id
    assert client.post(f"/api/v1/jobs/{identity}/retry").status_code == 400
    with session() as db:
        assert db.get(Job, identity).state == "failed"
        db.get(Job, active_id).state = "completed"
    assert client.post(f"/api/v1/jobs/{identity}/retry").status_code == 200
