import asyncio
import json
import sqlite3
import threading
import time
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import event

from app import db, jobs, main
from app.cinema import CinemaPages
from app.media import episode_status
from app.models import DownloadTask, Episode, Job, MediaFile, OrganizationPlan, Rule, Subscription, Work
from app.transfers import finish_builtin, transfer_progress


def test_media_occupancy_uses_covering_index(client, media_fixture):
    with db.engine.connect() as connection:
        plan = connection.exec_driver_sql("""EXPLAIN QUERY PLAN SELECT id FROM episodes e
            WHERE EXISTS (SELECT 1 FROM media_files f WHERE f.work_id=e.work_id
            AND f.season=e.season AND f.episode<=e.number
            AND coalesce(nullif(f.episode_end,0),f.episode)>=e.number AND f.state!='missing')""").all()
        assert any("COVERING INDEX ix_media_files_episode_lookup" in str(row) for row in plan)
        job_plan = connection.exec_driver_sql("""EXPLAIN QUERY PLAN SELECT id FROM jobs
            WHERE state='queued' AND kind='download' ORDER BY created_at,id LIMIT 1""").all()
        assert any("ix_jobs_state_kind_created" in str(row) for row in job_plan)
    with db.session() as session:
        assert session.get(MediaFile, media_fixture["file_id"]).path == str(media_fixture["source"])


def test_compact_detail_and_queue_keep_media_data_out_of_lists(client, media_fixture):
    probe = {"streams": [{"codec_type": "video", "width": 1280, "height": 720,
                          "tags": {"comment": "large probe data" * 40000}},
                         {"codec_type": "audio", "tags": {"comment": "x" * 50000}}]}
    with db.session() as session:
        media = session.get(MediaFile, media_fixture["file_id"])
        media.media_info, media.error = probe, "需要检查"
    detail = client.get(f"/api/v1/works/{media_fixture['work_id']}?compact=true")
    assert detail.status_code == 200
    assert len(detail.content) < 10000
    assert detail.json()["files"][0]["media_info"] == {
        "streams": [{"codec_type": "video", "width": 1280, "height": 720}]}
    queue = client.get("/api/v1/files?review=true&status=pending&page=1").json()
    assert queue["items"][0]["id"] == media_fixture["file_id"]
    assert "media_info" not in queue["items"][0]
    assert len(json.dumps(queue)) < 5000
    with db.session() as session:
        assert session.get(MediaFile, media_fixture["file_id"]).media_info == probe
    assert client.get(f"/api/v1/works/{media_fixture['work_id']}").json()["files"][0]["media_info"] == probe


def test_episode_status_and_subscriptions_use_bounded_queries(client, media_fixture):
    with db.session() as session:
        for index in range(12):
            work = Work(title=f"追番{index}", kind="tv", confirmed=True)
            session.add(work)
            session.flush()
            session.add_all([Episode(work_id=work.id, season=1, number=1, air_date="2020-01-01"),
                Episode(work_id=work.id, season=1, number=2, air_date="2020-01-01"),
                MediaFile(work_id=work.id, library_id=media_fixture["library_id"], path=f"/fixture/{index}.mkv",
                    season=1, episode=1, episode_end=2, state="organized"),
                Subscription(work_id=work.id, season=1, library_id=media_fixture["library_id"])])
    statements = []
    def record(_, __, statement, *args):
        statements.append(statement)
    event.listen(db.engine, "before_cursor_execute", record)
    try:
        with db.session() as session:
            values = episode_status(session, media_fixture["work_id"])
        assert len(statements) == 1 and values[0]["state"] == "collected"
        statements.clear()
        values = main.subscriptions()
        assert len(values) == 12 and len(statements) <= 9
        assert all(value["season_collected"] == value["season_total"] == 2 for value in values)
    finally:
        event.remove(db.engine, "before_cursor_execute", record)


def test_organization_history_does_not_read_probe_json(client, media_fixture):
    with db.session() as session:
        session.add(OrganizationPlan(state="completed", entries=[{
            "file_id": media_fixture["file_id"], "status": "completed", "target": "/fixture/archive.mkv"}]))
    statements = []
    def record(_, __, statement, *args):
        statements.append(statement)
    event.listen(db.engine, "before_cursor_execute", record)
    try:
        history = main.organization_history(page=1)
        assert history["items"][0]["file_id"] == media_fixture["file_id"]
        assert not any("media_files.media_info" in statement for statement in statements)
    finally:
        event.remove(db.engine, "before_cursor_execute", record)


def test_movie_detail_keeps_polling_until_background_work_finishes(client, media_fixture):
    with db.session() as session:
        work = Work(title="没有分集的电影", kind="movie", library_id=media_fixture["library_id"])
        session.add(work)
        session.flush()
        identity = work.id
    url = f"/api/v1/works/{identity}?compact=true"
    assert not client.get(url).json()["updating"]
    with db.session() as session:
        job = Job(kind="download", state="running")
        session.add(job)
        session.flush()
        job_id = job.id
    detail = client.get(url).json()
    assert not detail["episodes"] and detail["updating"]
    with db.session() as session:
        session.get(Job, job_id).state = "completed"
    assert not client.get(url).json()["updating"]


async def test_background_sqlite_contention_does_not_block_http(client, environment, monkeypatch):
    with db.session() as session:
        task = DownloadTask(title="锁争用", uri="https://fixture/video.mp4", resource_key="lock", state="downloading")
        session.add(task)
        session.flush()
        job = Job(kind="download", state="running", payload={"task_id": task.id})
        session.add(job)
        session.flush()
        task_id, job_id = task.id, job.id
    locked, released, updating, updated, stopped = [threading.Event() for _ in range(5)]
    def hold_writer():
        with sqlite3.connect(environment / "config" / "anitrick.db") as connection:
            connection.execute("BEGIN IMMEDIATE")
            locked.set()
            released.wait(5)
            connection.rollback()
    writer = threading.Thread(target=hold_writer)
    writer.start()
    await asyncio.to_thread(locked.wait, 5)

    async def transfer_worker():
        updating.set()
        try:
            update = transfer_progress(task_id, lambda amount, text: jobs.progress(job_id, amount, text))
            update(100, 1000, 100, "下载中", force=True)
            updated.set()
            await asyncio.Event().wait()
        finally:
            stopped.set()
    monkeypatch.setattr(jobs, "worker", transfer_worker)
    # This test isolates the actual transfer write, not the hourly retention write.
    async def idle_maintenance():
        await asyncio.Event().wait()
    monkeypatch.setattr("app.maintenance.maintenance_loop", idle_maintenance)
    try:
        async with jobs.background_service():
            assert await asyncio.to_thread(updating.wait, 5)
            gaps = []
            previous = time.monotonic()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as http:
                for _ in range(12):
                    response = await http.get("/api/health")
                    assert response.status_code == 200
                    await asyncio.sleep(0.015)
                    current = time.monotonic()
                    gaps.append(current - previous)
                    previous = current
            assert not updated.is_set()  # The write is still blocked throughout the HTTP probes.
            assert max(gaps) < 0.25
            released.set()
            assert await asyncio.to_thread(updated.wait, 5)
        assert stopped.is_set()
        assert not any(thread.name == "anitrick-jobs" for thread in threading.enumerate())
    finally:
        released.set()
        await asyncio.to_thread(writer.join)


async def test_publication_and_pause_are_serialized(client, environment, monkeypatch):
    root = environment / "media"
    partial, target = root / "partial.mp4", root / "final.mp4"
    partial.write_bytes(b"video")
    with db.session() as session:
        task = DownloadTask(title="即将完成", uri="https://fixture/video.mp4", resource_key="publish",
                            state="downloading", details={"builtin": True})
        session.add(task)
        session.flush()
        task_id = task.id
    monkeypatch.setattr("app.transfers.probe", AsyncMock(return_value={"streams": [{"codec_type": "video"}]}))
    monkeypatch.setattr("app.transfers.register_completed", AsyncMock())
    publishing, release = threading.Event(), threading.Event()
    import os
    replace = os.replace
    def hold_publication(source, destination):
        publishing.set()
        assert release.wait(5)
        replace(source, destination)
    monkeypatch.setattr("app.transfers.os.replace", hold_publication)
    transfer = asyncio.create_task(asyncio.to_thread(lambda: asyncio.run(finish_builtin(task_id, target, partial))))
    try:
        assert await asyncio.to_thread(publishing.wait, 5)
        pause = asyncio.create_task(main.download_action(task_id, {"action": "pause"}))
        await asyncio.sleep(0.05)
        assert not pause.done()
        release.set()
        await transfer
        with pytest.raises(ValueError, match="下载已完成"):
            await pause
        assert target.exists() and not partial.exists()
        with db.session() as session:
            assert session.get(DownloadTask, task_id).state == "completed"
    finally:
        release.set()
        await transfer


async def test_cinema_publishes_fast_source_without_losing_late_results(client, monkeypatch):
    with db.session() as session:
        session.add_all([Rule(name=name, document={"name": name, "provider": "maccms", "baseURL": f"https://{name}.test"})
                         for name in ["fast", "slow"]])
    gate = asyncio.Event()
    calls = []
    async def browse(provider, page):
        calls.append(provider.base)
        if "slow" in provider.base:
            await gate.wait()
        return {"items": [{"title": provider.base, "source": provider.base + "?ids=1", "kind": "movie"}],
                "has_more": page < 2}
    monkeypatch.setattr("app.vod.MacCMSProvider.browse", browse)
    browser = CinemaPages()
    try:
        first = await browser.get(1, "", "sources", 0)
        assert first["loading"] and len(first["items"]) == 1 and "fast" in first["items"][0]["title"]
        with db.session() as session:
            session.add(Work(title="扫描期间更新资料", kind="tv"))
        again = await browser.get(1, "", "sources", 0)
        assert again["items"] == first["items"] and len(calls) == 2
        gate.set()
        done = await browser.get(1, "", "sources", 0)
        assert not done["loading"] and len(done["items"]) == 2 and done["has_more"]
        await browser.get(1, "", "sources", 1)
        assert len(calls) == 4
        second = await browser.get(2, "", "sources", 0)
        assert not second["has_more"]
    finally:
        await browser.close()


async def test_cinema_shutdown_cancels_pending_reads(client, monkeypatch):
    started, stopped = asyncio.Event(), asyncio.Event()
    async def browse(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
    monkeypatch.setattr("app.cinema.browse_cinema", browse)
    browser = CinemaPages()
    first = await browser.get(1, "", "", 0)
    assert started.is_set() and first["loading"]
    await browser.close()
    assert stopped.is_set() and not browser.pages


async def test_cinema_cache_tracks_committed_sources_but_not_progress(client, monkeypatch):
    browse = AsyncMock(return_value={"items": [], "has_more": False, "errors": [], "catalog": "sources"})
    monkeypatch.setattr("app.cinema.browse_cinema", browse)
    browser = CinemaPages()
    try:
        await browser.get(1, "", "", 0)
        with db.session() as session:
            session.add(Job(kind="sync_downloads", state="completed"))
        await browser.get(1, "", "", 0)
        assert browse.await_count == 1
        with db.SessionLocal() as session:
            session.add(Rule(name="rollback", document={}))
            session.flush()
            session.rollback()
        await browser.get(1, "", "", 0)
        assert browse.await_count == 1
        with db.session() as session:
            session.add(Rule(name="committed", document={}))
        await browser.get(1, "", "", 0)
        assert browse.await_count == 2
    finally:
        await browser.close()
