from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx
from sqlalchemy import select

from app.db import session, set_setting
from app.jobs import run_job, schedule
from app.models import DownloadTask, Downloader, Episode, Feed, Job, Rule, Subscription, TorrentPreview
from app.subscriptions import check_subscription
from app.torrents import inspect_torrent
from app.transfers import dispatch_download, sync_downloads
from app.websites import advance_schedule, next_due


def bencode(value):
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(bencode(v) for v in value) + b"e"
    return b"d" + b"".join(bencode(k) + bencode(v) for k, v in sorted(value.items())) + b"e"


def torrent_content():
    return bencode({b"info": {b"name": "测试种子".encode(), b"files": [
        {b"length": 12, b"path": [b"Season 01", b"01.mkv"]},
        {b"length": 8, b"path": [b"Season 01", b"02.mkv"]},
        {b"length": 3, b"path": [b"readme.txt"]}]}})


def website_fixture(f):
    with session() as db:
        rule = Rule(name="测试站点", document={"name": "测试站点", "baseURL": "https://site.test", "searchURL": "/search?q=@keyword",
            "searchList": "//article", "searchName": "//a", "searchResult": "//a", "chapterRoads": "//section", "chapterResult": "//a"})
        db.add(rule)
        db.flush()
        return {"work_id": f["work_id"], "library_id": f["library_id"], "season": 1,
                "rule_id": rule.id, "source": "https://site.test/show/1", "road": 0}


def chapters(*numbers):
    return [{"name": "主线", "episodes": [{"title": f"第{n}集", "url": f"https://site.test/play/{n}"} for n in numbers]}]


async def test_torrent_preview_then_select_before_start_and_confirm_idempotency(client):
    content = torrent_content()
    response = client.post("/api/v1/downloads/torrent", files={"file": ("sample.torrent", content)}).json()
    assert len(response["files"]) == 3 and response["size"] == 23
    with session() as db:
        assert not db.scalar(select(DownloadTask))
        downloader = Downloader(name="qB", kind="qbittorrent", url="http://nas")
        db.add(downloader)
        db.flush()
        downloader_id = downloader.id
    body = {"preview_id": response["preview_id"], "selected_ids": [1], "downloader_id": downloader_id}
    assert client.post("/api/v1/downloads/torrent/confirm", json={**body, "selected_ids": []}).status_code == 400
    first = client.post("/api/v1/downloads/torrent/confirm", json=body).json()
    assert client.post("/api/v1/downloads/torrent/confirm", json=body).json() == {"id": first["id"], "created": False}
    remote = AsyncMock()
    remote.__aenter__.return_value = remote
    remote.add.return_value = "remote"
    initial = [{"index": 8, "name": "/downloads/测试种子/Season 01/01.mkv", "size": 12, "selected": True},
        {"index": 4, "name": "/downloads/测试种子/Season 01/02.mkv", "size": 8, "selected": True}]
    remote.files.side_effect = [initial, [{**f, "selected": f["index"] == 4} for f in initial]]
    with patch("app.transfers.adapter", return_value=remote):
        await dispatch_download(first["id"], lambda *_: None)
    assert remote.add.call_args.args[1]["paused"] is True
    assert remote.action.call_args_list[0].args == ("remote", "select")
    assert remote.action.call_args_list[0].kwargs == {"indices": [4]}
    assert remote.action.call_args_list[-1].args == ("remote", "resume")


@pytest.mark.parametrize("content", [b"garbage", b"de", b"d4:infod4:name2:..6:lengthi1eee",
    bencode({b"info": {b"name": b"safe", b"files": [1]}}),
    bencode({b"info": {b"name": b"safe", b"file tree": 3}}),
    bencode({b"info": {b"name": b"safe", b"files": [{b"path": [b"..", b"x"], b"length": 1}]}})])
def test_reject_unsafe_torrents(content):
    with pytest.raises(ValueError):
        inspect_torrent(content)


@pytest.mark.parametrize("state", ["completed", "failed", "cancelled"])
async def test_cleanup_keeps_file_and_history_and_remote_failure_stays_visible(client, environment, state):
    file = environment / "media" / "download.bin"
    file.write_bytes(b"KEEP")
    with session() as db:
        downloader = Downloader(name="qB", kind="qbittorrent", url="http://nas")
        db.add(downloader)
        db.flush()
        task = DownloadTask(title="finished", uri="magnet:test", resource_key="cleanup", state=state, progress=1 if state == "completed" else 0,
            downloader_id=downloader.id, remote_id="remote")
        db.add(task)
        db.flush()
        identity = task.id
        job = Job(kind="download", state="failed", payload={"task_id": identity})
        db.add(job)
        db.flush()
        job_id = job.id
    assert client.get("/api/v1/downloads").json()[0]["can_cleanup"]
    remote = AsyncMock()
    remote.__aenter__.return_value = remote
    remote.tasks.return_value = [{"id": "remote", "complete": True}]
    with patch("app.main.adapter", return_value=remote):
        remote.action.side_effect = ValueError("下载器离线")
        assert client.post(f"/api/v1/downloads/{identity}/cleanup").status_code == 400
        assert client.get("/api/v1/downloads").json()[0]["id"] == identity
        remote.action.side_effect = None
        assert client.post(f"/api/v1/downloads/{identity}/cleanup").status_code == 200
        remote.action.assert_called_with("remote", "remove")
    assert file.read_bytes() == b"KEEP"
    assert client.get("/api/v1/downloads").json() == []
    assert client.get("/api/v1/downloads?include_cleaned=true").json()[0]["resource_key"] == "cleanup"
    assert client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 400


async def test_completion_is_once_and_website_follow_starts_after_current_episode(client, media_fixture):
    data = website_fixture(media_fixture)
    snapshot = AsyncMock(return_value=chapters(1, 2, 3))
    with patch("app.resources.KazumiProvider.chapters", new=snapshot):
        preview = client.post("/api/v1/completion/preview", json=data).json()
        assert [e["state"] for e in preview["entries"]] == ["collected", "missing", "missing"]
        follow_body = {"kind": "kazumi", "work_id": data["work_id"], "library_id": data["library_id"], "season": 1,
            "binding": {k: v for k, v in data.items() if k not in {"work_id", "library_id", "season"}}}
        follow = client.post("/api/v1/subscriptions", json=follow_body)
        assert follow.status_code == 200, follow.text
        follow = follow.json()
        assert follow["baseline"] == 3 and follow["downloader_id"] is None and follow["schedule_kind"] == "daily"
        with session() as db:
            assert not db.scalar(select(DownloadTask))
        snapshot.return_value = chapters(1, 2, 3, 5)
        with patch("app.subscriptions.refresh_feed", new=AsyncMock()) as feed:
            await check_subscription(follow["id"], lambda *_: None)
            feed.assert_not_awaited()
        with session() as db:
            task = db.scalar(select(DownloadTask))
            assert task.episode == 5 and task.details["builtin"] and task.details["auto_organize"]
            episode = db.scalar(select(Episode).where(Episode.number == 5))
            assert episode.air_date is None and episode.source_info["provisional"]
            task.state = "failed"
            task.episode_key = None
        await check_subscription(follow["id"], lambda *_: None)
        with session() as db:
            assert len(list(db.scalars(select(DownloadTask)))) == 1
        result = client.post("/api/v1/completion/submit", json={"preview_id": preview["preview_id"], "selected_ids": ["1", "2"]})
        assert result.status_code == 200, result.text
        assert result.json()["added"] == 2  # Includes a website release with a future metadata date.
        assert client.post("/api/v1/completion/submit", json={"preview_id": preview["preview_id"], "selected_ids": ["1", "2"]}).json()["added"] == 0
        with session() as db:
            assert len(list(db.scalars(select(Subscription)))) == 1


async def test_follow_finishes_only_after_final_site_episode(client, media_fixture):
    data = website_fixture(media_fixture)
    body = {"kind": "kazumi", "work_id": data["work_id"], "library_id": data["library_id"], "season": 1,
        "binding": {k: v for k, v in data.items() if k not in {"work_id", "library_id", "season"}}}
    snapshot = AsyncMock(return_value=chapters(1, 2))
    with patch("app.resources.KazumiProvider.chapters", new=snapshot):
        follow = client.post("/api/v1/subscriptions", json=body).json()
        with session() as db:
            set_setting(db, "airing:" + data["work_id"], {"1": {"ended": True, "final_episode": 3}})
        await check_subscription(follow["id"], lambda *_: None)
        assert client.get("/api/v1/subscriptions").json()[0]["enabled"]
        snapshot.return_value = chapters(1, 2, 3)
        await check_subscription(follow["id"], lambda *_: None)
        item = client.get("/api/v1/subscriptions").json()[0]
        assert item["completed"] and not item["enabled"]
        with session() as db:
            assert db.scalar(select(DownloadTask)).episode == 3
        assert client.post("/api/v1/subscriptions", json=body).status_code == 400


def test_follow_cancel_and_reenable_reuses_record(client, media_fixture):
    data = website_fixture(media_fixture)
    body = {"kind": "kazumi", "work_id": data["work_id"], "library_id": data["library_id"], "season": 1,
            "binding": {k: v for k, v in data.items() if k not in {"work_id", "library_id", "season"}}}
    with patch("app.resources.KazumiProvider.chapters", new=AsyncMock(return_value=chapters(1, 2))):
        first = client.post("/api/v1/subscriptions", json=body).json()
    assert client.put(f"/api/v1/subscriptions/{first['id']}", json={**body, "binding": first["binding"], "enabled": False}).status_code == 200
    with patch("app.resources.KazumiProvider.chapters", new=AsyncMock(return_value=chapters(1, 2, 3))):
        second = client.post("/api/v1/subscriptions", json=body).json()
    assert first["id"] == second["id"] and second["baseline"] == 3
    work = client.get(f"/api/v1/works/{data['work_id']}").json()
    assert len(work["subscriptions"]) == 1 and work["subscriptions"][0]["enabled"]
    assert work["website_bindings"]["1"]["source"] == data["source"]
    assert client.get("/api/v1/downloads").json() == []


def test_failed_initial_snapshot_does_not_create_follow(client, media_fixture):
    data = website_fixture(media_fixture)
    with patch("app.resources.KazumiProvider.chapters", new=AsyncMock(side_effect=ValueError("来源不可用"))):
        response = client.post("/api/v1/subscriptions", json={"kind": "kazumi", "work_id": data["work_id"],
            "library_id": data["library_id"], "binding": {k: v for k, v in data.items() if k not in {"work_id", "library_id", "season"}}})
    assert response.status_code == 400
    with session() as db:
        assert not db.scalar(select(Subscription))


async def test_search_isolates_errors_and_retries_one_source(client, media_fixture):
    data = website_fixture(media_fixture)
    with session() as db:
        good = db.get(Rule, data["rule_id"])
        db.add(Rule(name="失败站点", document={**good.document, "name": "失败站点"}))
        db.add(Feed(name="空 RSS", url="https://rss.test"))
    async def search(provider, query):
        if provider.rule["name"] == "失败站点":
            raise ValueError("fixture error")
        return [{"title": query, "source": "https://site.test/show/1", "poster": ""}]
    job = client.post("/api/v1/resources/search", json={"q": "作品"}).json()
    with patch("app.resources.KazumiProvider.search", new=search):
        await run_job(job["id"])
    groups = client.get(f"/api/v1/resources/search/{job['id']}").json()["result"]["groups"]
    assert [g["state"] for g in groups].count("failed") == 1
    assert sum(len(g["items"]) for g in groups) == 1
    failed = next(g for g in groups if g["state"] == "failed")
    client.post(f"/api/v1/resources/search/{job['id']}/retry", json={"source_id": failed["id"]})
    with patch("app.resources.KazumiProvider.search", new=AsyncMock(return_value=[])) as retry:
        await run_job(job["id"])
        assert retry.await_count == 1


def test_daily_schedule_manual_check_and_catch_up(client, media_fixture):
    subscription = Subscription(schedule_kind="daily", timezone="Asia/Hong_Kong", interval_minutes=30)
    before = datetime(2026, 10, 10, 15, 59, tzinfo=timezone.utc)
    assert next_due(subscription, before) == "2026-10-10T16:00:00+00:00"
    subscription.next_check = next_due(subscription, before)
    advance_schedule(subscription, before)
    assert subscription.next_check == "2026-10-10T16:00:00+00:00"
    advance_schedule(subscription, datetime(2026, 10, 13, 1, tzinfo=timezone.utc))
    assert subscription.next_check == "2026-10-13T16:00:00+00:00"
    data = website_fixture(media_fixture)
    with session() as db:
        db.add(Subscription(kind="kazumi", work_id=data["work_id"], library_id=data["library_id"],
            binding=data, baseline=1, next_check="2020-01-01T00:00:00+00:00", schedule_kind="daily"))
    schedule()
    schedule()
    with session() as db:
        assert len(list(db.scalars(select(Job).where(Job.kind == "subscription")))) == 1


@respx.mock
async def test_builtin_http_download_retains_headers_and_archives(client, media_fixture):
    data = website_fixture(media_fixture)
    with session() as db:
        set_setting(db, "storage", {"download_path": str(media_fixture["source"].parent)})
    task = client.post("/api/v1/downloads", json={"origin": "resource", "builtin": True,
        "work_id": data["work_id"], "library_id": data["library_id"], "rule_id": data["rule_id"],
        "season": 1, "episode": 2, "uri": "https://site.test/watch/2", "resource_type": "page"}).json()
    media = respx.get("https://cdn.test/video.mp4").mock(return_value=httpx.Response(200, content=b"fake-video-data", headers={"Content-Type": "video/mp4"}))
    with patch("app.transfers.resolve_media", new=AsyncMock(return_value={"url": "https://cdn.test/video.mp4", "type": "http", "headers": {"Referer": "https://site.test/watch/2"}})), patch("app.transfers.shutil.which", return_value="ffprobe"), patch("app.transfers.probe", new=AsyncMock(return_value={"streams": [{"codec_type": "video"}]})):
        await dispatch_download(task["id"], lambda *_: None)
    assert media.calls[0].request.headers["referer"] == "https://site.test/watch/2"
    with session() as db:
        download = db.get(DownloadTask, task["id"])
        assert download.details["engine"] == "http" and download.state == "ready_to_archive"
        assert Path(download.details["local_path"]).exists()


async def test_missing_download_mount_blocks_only_that_task(client, media_fixture):
    with session() as db:
        downloader = Downloader(name="qB", kind="qbittorrent", url="http://nas")
        db.add(downloader)
        db.flush()
        task = DownloadTask(title="missing mount", uri="magnet:test", resource_key="mount", state="downloading",
            library_id=media_fixture["library_id"], downloader_id=downloader.id, remote_id="remote")
        db.add(task)
        db.flush()
        identity = task.id
    remote = AsyncMock()
    remote.__aenter__.return_value = remote
    remote.tasks.return_value = [{"id": "remote", "progress": 1, "state": "completed", "complete": True, "save_path": "/unmounted"}]
    remote.files.return_value = [{"name": "episode.mkv", "size": 1, "selected": True, "progress": 1}]
    with patch("app.transfers.adapter", return_value=remote):
        await sync_downloads()
    with session() as db:
        task = db.get(DownloadTask, identity)
        assert task.state == "awaiting_path" and "Docker" in task.error
        assert not task.details.get("file_ids")
    assert not any(c.args[1] == "remove" for c in remote.action.call_args_list)


def test_expired_torrent_previews_are_removed(client):
    with session() as db:
        db.add(TorrentPreview(name="old", uri="torrent:test", files=[], expires_at="2020-01-01T00:00:00+00:00"))
    schedule()
    with session() as db:
        assert not db.scalar(select(TorrentPreview))


async def test_backup_follows_only_verified_same_season_and_keeps_primary(client, media_fixture):
    from app.schemas import WebsiteInput
    from app.source_library import save_website_source
    data = website_fixture(media_fixture)
    body = {"kind": "kazumi", **{k: data[k] for k in ("work_id", "library_id", "season")},
            "binding": {k: data[k] for k in ("rule_id", "source", "road")}}
    with patch("app.resources.KazumiProvider.chapters", new=AsyncMock(return_value=chapters(1, 2))):
        follow = client.post("/api/v1/subscriptions", json=body).json()
        path = "/api/v1/subscriptions/" + follow["id"]
        backup = {**data, "source": "https://site.test/show/backup"}
        assert client.put(path + "/backup", json=backup).status_code == 400
        with session() as db:
            save_website_source(db, WebsiteInput(**backup))
        assert client.put(path + "/backup", json=backup).status_code == 200
        assert client.get(path + "/diagnostics").json()["backup"] == 0
    with patch("app.resources.KazumiProvider.chapters", new=AsyncMock(side_effect=[httpx.ConnectError("offline"), chapters(1, 2, 3)])):
        await check_subscription(follow["id"], lambda *_: None)
    item = client.get("/api/v1/subscriptions").json()[0]
    assert item["tracking"]["fallback"] and item["tracking"]["latest"] == 3
    assert item["binding"]["source"] == data["source"]
    with session() as db:
        assert db.scalar(select(DownloadTask)).details["source_selection"]["source"] == backup["source"]
    assert client.put(path + "/backup", content="null", headers={"Content-Type": "application/json"}).status_code == 200
    assert client.get(path + "/diagnostics").json()["backup"] == -1
