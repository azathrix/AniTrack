from pathlib import Path
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.db import session
from app.jobs import enqueue, run_job, schedule
from app.media import scan_library
from app.models import DownloadTask, Downloader, Feed, Job, Library, MediaFile, Work
from app.nfo import read_nfo
from app.organizer import execute_plan, make_plan
from app.transfers import archive_download, sync_downloads, organize_downloads


async def test_partial_organization_preserves_unselected_file(client, media_fixture):
    f = media_fixture
    other_path = f["source"].with_name("第二集.mkv")
    other_path.write_bytes(b"second episode")
    with session() as db:
        other = MediaFile(path=str(other_path), work_id=f["work_id"], library_id=f["library_id"], season=1, episode=2,
                          size=other_path.stat().st_size, mtime=other_path.stat().st_mtime, state="matched")
        db.add(other)
        db.flush()
        task = DownloadTask(title="两集", uri="https://example.test/media", resource_key="partial-test", state="completed",
                            details={"file_ids": [f["file_id"], other.id]})
        db.add(task)
        db.flush()
        identity = task.id
        plan = make_plan(db, [f["file_id"]])
        plan_id = plan.id
    await organize_downloads(plan_id, [identity], lambda *_: None)
    with session() as db:
        task = db.get(DownloadTask, identity)
        assert task.state == "awaiting_approval"
        assert task.details["organized_files"] == 1
        assert db.get(MediaFile, f["file_id"]).state == "organized"
    assert other_path.read_bytes() == b"second episode"


def remote_fixture(f, auto=False):
    with session() as db:
        downloader = Downloader(name="qB", kind="qbittorrent", url="http://nas", options={})
        db.add(downloader)
        db.flush()
        db.get(Library, f["library_id"]).auto_organize = auto
        task = DownloadTask(downloader_id=downloader.id, remote_id="remote-1", resource_key="unique",
            work_id=f["work_id"], library_id=f["library_id"], title="测试番剧", uri="magnet:test", state="downloading",
            season=1, episode=1, details={"origin": "subscription" if auto else "manual", "auto_organize": auto})
        db.add(task)
        db.flush()
        identity = task.id
    remote = AsyncMock()
    remote.__aenter__.return_value = remote
    remote.tasks.return_value = [{"id": "remote-1", "name": "测试番剧", "progress": 1, "state": "completed",
                                  "complete": True, "save_path": str(f["source"].parent)}]
    remote.files.return_value = [{"name": f["source"].name, "selected": True, "progress": 1, "size": f["source"].stat().st_size}]
    return identity, remote


async def test_first_download_requires_preview_and_detaches_before_move(media_fixture):
    f = media_fixture
    identity, remote = remote_fixture(f)
    with patch("app.transfers.adapter", return_value=remote):
        await sync_downloads()
        with session() as db:
            task = db.get(DownloadTask, identity)
            assert task.state == "awaiting_approval"
            plan = make_plan(db, task.details["file_ids"])
            plan_id = plan.id
        assert f["source"].exists()
        async def action(_identity, operation):
            if operation == "remove":
                assert f["source"].exists(), "must remove only the remote task before moving files"
        remote.action.side_effect = action
        await archive_download(identity, plan_id, lambda *_: None)
    with session() as db:
        assert db.get(DownloadTask, identity).state == "archived"
        assert db.get(DownloadTask, identity).details["detached"]
    assert not f["source"].exists()
    assert remote.action.call_args_list[-1].args[1] == "remove"


async def test_owned_files_cannot_bypass_archive_via_library_scan(media_fixture):
    f = media_fixture
    identity, remote = remote_fixture(f, auto=True)
    with patch("app.transfers.adapter", return_value=remote):
        await sync_downloads()
    with patch("app.downloaders.adapter", return_value=remote):
        await scan_library(f["library_id"], lambda *_: None)
    with session() as db:
        jobs = list(db.scalars(select(Job)))
        assert [j.kind for j in jobs] == ["archive"]
        assert db.get(DownloadTask, identity).state == "ready_to_archive"
    assert f["source"].exists()


async def test_download_failure_releases_episode_and_retry_cannot_duplicate(client, media_fixture):
    f = media_fixture
    body = {"uri": "https://example.org/one.mkv", "work_id": f["work_id"], "season": 1, "episode": 2}
    first = client.post("/api/v1/downloads", json=body).json()
    with session() as db:
        job = db.scalar(select(Job).where(Job.kind == "download"))
        job_id = job.id
    with patch("app.transfers.dispatch_download", side_effect=ValueError("下载器离线")):
        await run_job(job_id)
    second = client.post("/api/v1/downloads", json={**body, "uri": "https://example.org/two.mkv"}).json()
    assert second["created"] and second["id"] != first["id"]
    assert client.post(f"/api/v1/downloads/{first['id']}/action", json={"action": "retry"}).status_code == 400
    assert client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 400


async def test_failed_scan_is_not_rescheduled_every_tick(client, environment):
    with session() as db:
        library = Library(name="已掉线", path=str(environment / "media" / "offline"))
        db.add(library)
        db.flush()
        job_id = enqueue(db, "scan", {"library_id": library.id}).id
        db.add(Feed(name="来源", url="https://example.org/rss"))
    await run_job(job_id)
    schedule()
    schedule()
    with session() as db:
        assert len(list(db.scalars(select(Job).where(Job.kind == "scan")))) == 1
        assert len(list(db.scalars(select(Job).where(Job.kind == "feed")))) == 1


async def test_multiepisode_nfo_uses_jellyfin_end_tag(media_fixture):
    f = media_fixture
    with session() as db:
        db.get(MediaFile, f["file_id"]).episode_end = 2
        plan_id = make_plan(db, [f["file_id"]]).id
    await execute_plan(plan_id, lambda *_: None)
    with session() as db:
        target = Path(db.get(MediaFile, f["file_id"]).path)
    nfo = read_nfo(target.with_suffix(".nfo"))
    assert (nfo["episode"], nfo["episodenumberend"], nfo["title"]) == ("1", "2", "相遇 / 再会")
    assert "S01E01-E02" in target.name


def test_matching_unconfirmed_files_retains_library_and_removes_no_user_binding(client, media_fixture):
    f = media_fixture
    with session() as db:
        work = db.get(Work, f["work_id"])
        work.confirmed = False
    metadata = {"title": "更正后的作品", "kind": "tv", "external_ids": {"tmdb": "123"}, "seasons": [], "episodes": []}
    with patch("app.providers.TMDB.detail", new=AsyncMock(return_value=metadata)):
        result = client.post("/api/v1/metadata/import", json={"provider": "tmdb", "external_id": "123",
            "files": [{"id": f["file_id"], "season": 1, "episode": 1}]})
    assert result.status_code == 200
    assert result.json()["id"] == f["work_id"]
    assert result.json()["library_id"] == f["library_id"]
    preview = client.post("/api/v1/organization/preview", json={"file_ids": [f["file_id"]]}).json()
    assert preview["entries"][0]["status"] == "ready"


def test_mapping_save_replaces_old_rows_atomically(client, media_fixture):
    url = f"/api/v1/works/{media_fixture['work_id']}/mappings"
    value = {"source": "absolute", "source_episode": "13", "season": 2, "episode": 1}
    assert client.put(url, json=[value]).status_code == 200
    assert client.put(url, json=[value, value]).status_code == 400
    detail_url = f"/api/v1/works/{media_fixture['work_id']}"
    assert len(client.get(detail_url).json()["mappings"]) == 1
    assert client.put(url, json=[]).status_code == 200
    assert not client.get(detail_url).json()["mappings"]
async def test_seed_goal_delays_archive_until_reached(media_fixture):
    f = media_fixture
    identity, remote = remote_fixture(f, auto=True)
    with session() as db:
        downloader = db.get(Downloader, db.get(DownloadTask, identity).downloader_id)
        downloader.options = {"archive_policy": "seed", "seed_ratio": 2, "seed_minutes": 0}
    remote.tasks.return_value[0]["ratio"] = 1
    with patch("app.transfers.adapter", return_value=remote):
        await sync_downloads()
        with session() as db:
            assert db.get(DownloadTask, identity).state == "seeding"
        assert not remote.action.called
        remote.tasks.return_value[0]["ratio"] = 2
        await sync_downloads()
    with session() as db:
        assert db.get(DownloadTask, identity).state == "ready_to_archive"
    assert remote.action.call_args.args == ("remote-1", "pause")


def test_correcting_wrong_tmdb_replaces_only_provider_structure(media_fixture):
    from app.models import Episode, EpisodeMapping
    from app.providers import save_metadata
    f = media_fixture
    with session() as db:
        db.add(EpisodeMapping(work_id=f["work_id"], source="absolute", source_episode="1", season=3, episode=1))
        save_metadata(db, {"title": "正确作品", "kind": "tv", "external_ids": {"tmdb": "987"},
            "seasons": [{"number": 3}], "episodes": [{"season": 3, "number": 1, "title": "新的一季"}]}, f["work_id"])
    with session() as db:
        assert [(e.season, e.number) for e in db.scalars(select(Episode))] == [(3, 1)]
        assert db.scalar(select(EpisodeMapping)).season == 3
        assert db.get(MediaFile, f["file_id"]).episode == 1


def test_reject_inverted_episode_range(client, media_fixture):
    response = client.put(f"/api/v1/files/{media_fixture['file_id']}", json={"episode": 5, "episode_end": 2})
    assert response.status_code == 400
    with session() as db:
        assert db.get(MediaFile, media_fixture["file_id"]).episode == 1
