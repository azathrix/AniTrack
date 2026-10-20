import base64
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.db import session
from app.jobs import run_job
from app.models import DownloadTask, Downloader, Job, Rule
from app.resources import resource_key
from app.security import decrypt, encrypt
from app.transfers import dispatch_download


TORRENT = b"d4:infod6:lengthi1e4:name8:test.mkv12:piece lengthi16384e6:pieces20:aaaaaaaaaaaaaaaaaaaaee"


def failed_torrent(client):
    uri = client.post("/api/v1/downloads/torrent", files={"file": ("test.torrent", TORRENT)}).json()["uri"]
    with session() as db:
        downloader = Downloader(name="测试 qB", kind="qbittorrent", url="http://nas")
        db.add(downloader)
        task = DownloadTask(uri=uri, resource_key=resource_key(uri), title="test.torrent", state="failed",
            error="请选择下载器；HTTP 直链需要 aria2", details={"origin": "manual", "resource_type": "auto",
            "headers_secret": encrypt({"Referer": "https://source.example"})})
        db.add(task)
        db.flush()
        db.add(Job(kind="download", payload={"task_id": task.id}, state="failed"))
        return task.id, downloader.id, uri


async def test_edit_failed_uploaded_torrent_keeps_identity_and_retries(client):
    identity, downloader, uri = failed_torrent(client)
    url = f"/api/v1/downloads/{identity}"
    settings = client.get(url).json()
    assert settings["uri"] == uri and "headers_secret" not in settings
    result = client.put(url, json={**settings, "downloader_id": downloader, "title": "我的种子"})
    assert result.status_code == 200, result.text
    with session() as db:
        task = db.get(DownloadTask, identity)
        assert task.state == "failed" and task.uri == uri
        assert task.downloader_id == downloader and task.title == "我的种子"
        assert decrypt(task.details["headers_secret"]) == {"Referer": "https://source.example"}
        assert len(list(db.scalars(select(DownloadTask)))) == 1
        assert not db.scalar(select(Job).where(Job.state == "queued"))
    retry = client.post(url + "/action", json={"action": "retry"})
    assert retry.status_code == 200
    remote = AsyncMock()
    remote.__aenter__.return_value = remote
    remote.add.return_value = "torrent-hash"
    with patch("app.transfers.adapter", return_value=remote):
        await run_job(retry.json()["id"])
    assert remote.add.call_args.args[0] == uri
    with session() as db:
        task = db.get(DownloadTask, identity)
        assert task.state == "downloading" and task.remote_id == "torrent-hash"
        assert len(list(db.scalars(select(DownloadTask)))) == 1


def test_download_details_include_source_and_current_cleanup_state(client):
    with session() as db:
        rule = Rule(name="测试来源", document={})
        db.add(rule)
        db.flush()
        task = DownloadTask(title="测试第24集", uri="https://source.test/play/24", resource_key="source-info", state="failed",
            details={"resource_type": "page", "rule_id": rule.id, "headers_secret": encrypt({"Cookie": "private"}),
                "source_selection": {"source": "https://source.test/show/1", "road": 1, "road_name": "线路 2", "title": "第24集"}})
        db.add(task)
        db.flush()
        identity = task.id
    result = client.get(f"/api/v1/downloads/{identity}").json()
    assert result["source_info"] == {"name": "测试来源", "road": "线路 2", "episode": "第24集",
        "work_url": "https://source.test/show/1", "url": "https://source.test/play/24", "is_page": True}
    assert result["can_cleanup"] and "private" not in str(result)
    with session() as db:
        db.get(DownloadTask, identity).state = "queued"
    assert not client.get(f"/api/v1/downloads/{identity}").json()["can_cleanup"]


@pytest.mark.parametrize("uri", ["magnet:?xt=urn:btih:" + "a" * 40, "torrent:" + base64.b64encode(TORRENT).decode()])
def test_bittorrent_requires_downloader_before_queuing(client, uri):
    response = client.post("/api/v1/downloads", json={"uri": uri})
    assert response.status_code == 400 and "种子或磁链需要选择下载器" in response.json()["detail"]
    with session() as db:
        assert not db.scalar(select(DownloadTask))
        assert not db.scalar(select(Job))


def test_edit_rejects_invalid_downloader_and_duplicate_resource_atomically(client):
    identity, downloader, uri = failed_torrent(client)
    url = f"/api/v1/downloads/{identity}"
    assert client.put(url, json={"uri": uri, "downloader_id": "missing"}).status_code == 400
    other_uri = "magnet:?xt=urn:btih:" + "b" * 40
    assert client.post("/api/v1/downloads", json={"uri": other_uri, "downloader_id": downloader}).status_code == 200
    response = client.put(url, json={"uri": other_uri, "downloader_id": downloader})
    assert response.status_code == 400 and "已有下载任务" in response.json()["detail"]
    with session() as db:
        assert db.get(DownloadTask, identity).uri == uri
        assert db.get(DownloadTask, identity).downloader_id is None


@pytest.mark.parametrize("state,job_state", [("downloading", "failed"), ("failed", "running"), ("cancelled", "queued")])
def test_edit_cannot_race_active_jobs(client, state, job_state):
    identity, downloader, uri = failed_torrent(client)
    with session() as db:
        db.get(DownloadTask, identity).state = state
        db.scalar(select(Job)).state = job_state
    response = client.put(f"/api/v1/downloads/{identity}", json={"uri": uri, "downloader_id": downloader})
    assert response.status_code == 400


async def test_remote_retry_resumes_and_does_not_duplicate_submission(client):
    identity, downloader, uri = failed_torrent(client)
    with session() as db:
        task = db.get(DownloadTask, identity)
        task.downloader_id, task.remote_id = downloader, "remote"
    url = f"/api/v1/downloads/{identity}"
    response = client.put(url, json={"uri": "https://example.org/another.torrent", "downloader_id": downloader})
    assert response.status_code == 400 and "远端仍有此任务" in response.json()["detail"]
    assert client.put(url, json={"uri": uri, "downloader_id": downloader, "title": "新名称"}).status_code == 200
    remote = AsyncMock()
    remote.__aenter__.return_value = remote
    remote.tasks.return_value = [{"id": "remote", "complete": False}]
    with patch("app.transfers.adapter", return_value=remote):
        await dispatch_download(identity, lambda *_: None)
    remote.action.assert_awaited_once_with("remote", "resume")
    remote.add.assert_not_awaited()


def test_edit_preserves_resource_origin_and_archive_mapping(client, media_fixture):
    identity, downloader, uri = failed_torrent(client)
    with session() as db:
        task = db.get(DownloadTask, identity)
        task.work_id = media_fixture["work_id"]
        task.details = {**task.details, "origin": "resource"}
    response = client.put(f"/api/v1/downloads/{identity}", json={"uri": uri, "downloader_id": downloader,
        "library_id": media_fixture["library_id"], "season": 1, "episode": 2, "origin": "manual"})
    assert response.status_code == 200
    with session() as db:
        task = db.get(DownloadTask, identity)
        assert task.details["origin"] == "resource" and task.details["auto_organize"]
        assert (task.season, task.episode) == (1, 2)
