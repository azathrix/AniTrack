from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.db import session
from app.jobs import run_job
from app.models import DownloadTask, Downloader, EpisodeMapping, Job, Library, MediaFile, Resource, Subscription, Work
from app.nfo import read_nfo
from app.subscriptions import check_subscription
from app.transfers import register_completed


def completed_files(f, names):
    rows = []
    for name in names:
        path = f["source"].parent / name
        path.write_bytes(b"COMPLETED DOWNLOAD FIXTURE")
        rows.append({"path": str(path), "name": name})
    return rows


def submit(client, f, **overrides):
    body = {"uri": "https://example.org/episode.mkv", "work_id": f["work_id"],
            "library_id": f["library_id"], "origin": "resource", "season": 1, "episode": 2, **overrides}
    response = client.post("/api/v1/downloads", json=body)
    assert response.status_code == 200, response.text
    return response.json()["id"]


@pytest.mark.parametrize("origin,kind", [("subscription", "tv"), ("resource", "tv"), ("resource", "movie")])
async def test_known_download_archives_without_review_and_preserves_target_mapping(client, media_fixture, origin, kind):
    f = media_fixture
    with session() as db:
        db.get(Work, f["work_id"]).kind = kind
        db.get(Library, f["library_id"]).kind = kind
        if kind == "movie":
            # This case downloads an uncollected movie; the shared TV fixture's
            # existing episode must not count as an already collected movie.
            db.get(MediaFile, f["file_id"]).work_id = None
        # The selected episode is a target number, not a source absolute number.
        db.add(EpisodeMapping(work_id=f["work_id"], source="absolute", source_episode="2", season=5, episode=4))
    identity = submit(client, f, origin=origin, episode=None if kind == "movie" else 2)
    files = completed_files(f, ["source S09E99.mkv"])
    await register_completed(identity, files)
    await register_completed(identity, files)  # A repeated completion must not create a second archive.
    with session() as db:
        task = db.get(DownloadTask, identity)
        assert task.state == "ready_to_archive" and task.details["auto_organize"]
        file_id = task.details["file_ids"][0]
        jobs = list(db.scalars(select(Job).where(Job.kind == "archive")))
        assert len(jobs) == 1
        job_id = jobs[0].id
        media = db.get(MediaFile, file_id)
        assert (media.season, media.episode) == ((1, 2) if kind == "tv" else (None, None))
    assert not any(row["id"] == file_id for row in client.get("/api/v1/files?review=true").json())
    await run_job(job_id)
    with session() as db:
        assert db.get(DownloadTask, identity).state == "archived"
        media = db.get(MediaFile, file_id)
        assert media.state == "organized"
        target = Path(media.path)
    assert target.exists() and not Path(files[0]["path"]).exists()
    assert read_nfo(target.with_suffix(".nfo"))["title"] == ("再会" if kind == "tv" else "测试番剧")
    assert not any(row["id"] == file_id for row in client.get("/api/v1/files?review=true").json())


@pytest.mark.parametrize("known_work", [True, False])
async def test_manual_download_always_waits_even_with_library_auto_organize(client, media_fixture, known_work):
    f = media_fixture
    with session() as db:
        db.get(Library, f["library_id"]).auto_organize = True
    identity = submit(client, f, origin="manual", work_id=f["work_id"] if known_work else None)
    files = completed_files(f, ["manual S01E02.mkv"])
    await register_completed(identity, files)
    with session() as db:
        task = db.get(DownloadTask, identity)
        assert task.state == ("awaiting_approval" if known_work else "awaiting_match")
        assert not task.details["auto_organize"]
        assert not db.scalar(select(Job).where(Job.kind == "archive"))
        file_id = task.details["file_ids"][0]
    assert any(row["id"] == file_id for row in client.get("/api/v1/files?review=true").json())
    assert Path(files[0]["path"]).exists()


@pytest.mark.parametrize("names,overrides", [
    (["batch S01E02.mkv", "batch S01E03.mkv"], {}),
    (["merged S01E02-E03.mkv"], {}),
    (["merged S01E02-03.mkv"], {}),
    (["merged S01E02E03.mkv"], {}),
    (["opaque.mkv"], {"season": None, "episode": None}),
    (["batch.mkv"], {"episode_end": 3}),
])
async def test_uncertain_resources_enter_review_without_moving(client, media_fixture, names, overrides):
    f = media_fixture
    identity = submit(client, f, **overrides)
    files = completed_files(f, names)
    await register_completed(identity, files)
    with session() as db:
        task = db.get(DownloadTask, identity)
        assert task.state in {"awaiting_match", "awaiting_approval"}
        ids = set(task.details["file_ids"])
        assert not db.scalar(select(Job).where(Job.kind == "archive"))
    review = client.get("/api/v1/files?review=true").json()
    assert ids.issubset({row["id"] for row in review})
    assert all(Path(item["path"]).exists() for item in files)


async def test_archive_failure_becomes_actionable_and_retry_finishes(client, media_fixture):
    f = media_fixture
    identity = submit(client, f)
    files = completed_files(f, ["episode S01E02.mkv"])
    await register_completed(identity, files)
    with session() as db:
        job_id = db.scalar(select(Job).where(Job.kind == "archive")).id
        file_id = db.get(DownloadTask, identity).details["file_ids"][0]
    with patch("app.transfers.archive_download", new=AsyncMock(side_effect=ValueError("下载器连接失败"))):
        await run_job(job_id)
    row = next(row for row in client.get("/api/v1/files?review=true").json() if row["id"] == file_id)
    assert row["attention_state"] == "failed" and "下载器连接失败" in row["attention_reason"]
    assert Path(files[0]["path"]).exists()
    assert client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 200
    await run_job(job_id)
    with session() as db:
        assert db.get(DownloadTask, identity).state == "archived"
    assert not any(row["id"] == file_id for row in client.get("/api/v1/files?review=true").json())


async def test_automatic_target_conflict_stops_for_review(client, media_fixture):
    from app.organizer import target_path
    f = media_fixture
    identity = submit(client, f)
    files = completed_files(f, ["new S01E02.mkv"])
    with session() as db:
        target = target_path(db, MediaFile(path=files[0]["path"], season=1, episode=2),
            db.get(Work, f["work_id"]), db.get(Library, f["library_id"]))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"EXISTING VERSION")
    await register_completed(identity, files)
    with session() as db:
        task = db.get(DownloadTask, identity)
        assert task.state == "awaiting_match"
        file_id = task.details["file_ids"][0]
        assert not db.scalar(select(Job).where(Job.kind == "archive"))
    row = next(row for row in client.get("/api/v1/files?review=true").json() if row["id"] == file_id)
    assert row["attention_state"] == "conflict"
    assert target.read_bytes() == b"EXISTING VERSION" and Path(files[0]["path"]).exists()


async def test_rss_rule_marks_download_for_automatic_archive(media_fixture):
    f = media_fixture
    with session() as db:
        downloader = Downloader(name="test", kind="qbittorrent", url="http://nas")
        db.add(downloader)
        db.flush()
        subscription = Subscription(work_id=f["work_id"], library_id=f["library_id"],
            downloader_id=downloader.id, season=1, filters={})
        db.add(subscription)
        db.add(Resource(key="rss-example", title="测试番剧 - 02", uri="magnet:?xt=urn:btih:" + "a" * 40,
                        parsed={"episode": 2}))
        db.flush()
        subscription_id = subscription.id
    assert (await check_subscription(subscription_id, lambda *_: None))["added"] == 1
    with session() as db:
        task = db.scalar(select(DownloadTask))
        assert task.details["origin"] == "subscription" and task.details["auto_organize"]
        identity = task.id
    await register_completed(identity, completed_files(f, ["rss S01E02.mkv"]))
    with session() as db:
        assert db.get(DownloadTask, identity).state == "ready_to_archive"
