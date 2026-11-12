import asyncio
import sqlite3
import threading
import time
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from sqlalchemy import event, select

from app import db, main
from app.models import Episode, Library, MediaFile, Rule, Season, Work
from app.providers import Bangumi, TMDB, cached_request, save_metadata
from app.schemas import SourceCollectInput
from app.source_library import collect_source


def metadata(identity="501", count=300):
    return {"provider": "tmdb", "external_id": identity, "external_ids": {"tmdb": identity},
            "kind": "tv", "title": "长篇录入", "seasons": [{"number": 1, "title": "第一季"}],
            "episodes": [{"season": 1, "number": n, "title": f"第{n}集"} for n in range(1, count + 1)]}


def source_input(environment):
    with db.session() as session:
        library = Library(name="剧集", kind="tv", path=str(environment / "media"))
        rule = Rule(name="录入来源", document={"name": "录入来源", "provider": "maccms", "baseURL": "https://source.test/api"})
        session.add_all([library, rule])
        session.flush()
        return SourceCollectInput(rule_id=rule.id, source="https://source.test/api?ids=1",
                                  library_id=library.id, kind="tv", external_id="501")


def test_metadata_save_batches_episode_reads_and_preserves_existing_fields(client):
    with db.session() as session:
        work = save_metadata(session, metadata(count=2))
        session.flush()
        identity = work.id
        first = session.scalar(select(Episode).where(Episode.work_id == identity, Episode.number == 1))
        first.overview, first.source_info = "保留简介", {"provisional": True, "rule_id": "saved"}
        session.add(Season(work_id=identity, number=2, title="另一季"))
        session.add(Episode(work_id=identity, season=2, number=1, title="保留另一季"))
    reads = []
    def count_reads(_, __, statement, ___, ____, _____):
        if statement.lstrip().upper().startswith("SELECT") and ("FROM episodes" in statement or "FROM seasons" in statement):
            reads.append(statement)
    event.listen(db.engine, "before_cursor_execute", count_reads)
    try:
        with db.session() as session:
            data = metadata()
            data["episodes"][0]["air_date"] = "2026-01-01"
            save_metadata(session, data, identity)
    finally:
        event.remove(db.engine, "before_cursor_execute", count_reads)
    assert len(reads) <= 2
    with db.session() as session:
        episodes = list(session.scalars(select(Episode).where(Episode.work_id == identity)))
        assert len(episodes) == 301
        first = next(e for e in episodes if e.season == 1 and e.number == 1)
        assert first.overview == "保留简介" and first.source_info == {"provisional": False, "rule_id": "saved"}
        assert next(e for e in episodes if e.season == 2).title == "保留另一季"


@pytest.mark.parametrize("operation", ["cache", "import", "collect", "preview"])
@respx.mock
async def test_import_writes_do_not_block_http_when_downloader_holds_sqlite(client, environment, monkeypatch, operation):
    data = source_input(environment)
    if operation == "preview":
        with db.session() as session:
            work = save_metadata(session, metadata(count=4), library_id=data.library_id)
            session.flush()
            data.work_id = work.id
    monkeypatch.setattr("app.providers.TMDB.detail", AsyncMock(return_value=metadata(count=4)))
    monkeypatch.setattr("app.vod.MacCMSProvider.chapters", AsyncMock(return_value=[{"name": "高清", "episodes": []}]))
    respx.get("https://metadata.test/item").respond(200, json={"title": "缓存"})
    locked, release = threading.Event(), threading.Event()
    def writer():
        with sqlite3.connect(environment / "config" / "anitrick.db") as connection:
            connection.execute("BEGIN IMMEDIATE")
            locked.set()
            release.wait(1.2)  # Also releases the old blocking implementation, so a regression cannot hang the suite.
            connection.rollback()
    thread = threading.Thread(target=writer)
    thread.start()
    assert await asyncio.to_thread(locked.wait, 5)
    task = None
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://testserver",
                                     cookies=client.cookies, headers={"X-Anitrick-Request": "1"}) as http:
            if operation == "cache":
                task = asyncio.create_task(cached_request("https://metadata.test/item"))
            elif operation == "collect":
                task = asyncio.create_task(http.post("/api/v1/resources/collect", json=data.model_dump()))
            elif operation == "preview":
                task = asyncio.create_task(http.post("/api/v1/completion/preview", json={
                    key: value for key, value in data.model_dump().items() if key not in {"provider", "external_id", "kind", "allow_new", "episode_offset", "source_episode_offset"}}))
            else:
                task = asyncio.create_task(http.post("/api/v1/metadata/import", json={"provider": "tmdb", "external_id": "501", "kind": "tv"}))
            start = time.monotonic()
            await asyncio.sleep(0.08)
            elapsed = time.monotonic() - start
            response = await http.get("/api/health")
            assert response.status_code == 200
            assert elapsed < 0.4
            assert not task.done()
            release.set()
            result = await task
            if operation == "cache":
                assert result == {"title": "缓存"}
            else:
                assert result.status_code == 200, result.text
    finally:
        release.set()
        if task:
            await task
        await asyncio.to_thread(thread.join)


async def test_source_collection_fetches_independent_sources_concurrently(client, environment, monkeypatch):
    data = source_input(environment)
    chapters_started, detail_started = asyncio.Event(), asyncio.Event()
    async def chapters(*args):
        chapters_started.set()
        await asyncio.wait_for(detail_started.wait(), 1)
        return [{"name": "高清", "episodes": []}]
    async def detail(*args):
        detail_started.set()
        await asyncio.wait_for(chapters_started.wait(), 1)
        return metadata(count=2)
    monkeypatch.setattr("app.vod.MacCMSProvider.chapters", chapters)
    monkeypatch.setattr("app.providers.TMDB.detail", detail)
    identity = await collect_source(data)
    with db.session() as session:
        assert session.get(Work, identity).confirmed


async def test_collect_existing_identity_does_not_refetch_metadata(client, environment, monkeypatch):
    data = source_input(environment)
    with db.session() as session:
        work = save_metadata(session, metadata(count=2))
        work.title = "手工名称"
        session.flush()
        identity = work.id
    detail = AsyncMock(side_effect=AssertionError("已录入的作品不应重新请求元数据"))
    monkeypatch.setattr("app.providers.TMDB.detail", detail)
    monkeypatch.setattr("app.vod.MacCMSProvider.chapters", AsyncMock(return_value=[{"name": "高清", "episodes": []}]))
    assert await collect_source(data) == identity
    detail.assert_not_called()
    with db.session() as session:
        assert session.get(Work, identity).title == "手工名称"


async def test_failed_collection_cancels_other_source_without_saving(client, environment, monkeypatch):
    data = source_input(environment)
    started, cancelled = asyncio.Event(), asyncio.Event()
    async def detail(*args):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
    async def chapters(*args):
        await started.wait()
        raise ValueError("来源暂时不可用")
    monkeypatch.setattr("app.providers.TMDB.detail", detail)
    monkeypatch.setattr("app.vod.MacCMSProvider.chapters", chapters)
    with pytest.raises(ValueError, match="来源暂时不可用"):
        await collect_source(data)
    assert cancelled.is_set()
    with db.session() as session:
        assert not session.scalar(select(Work))


@respx.mock
async def test_tmdb_reuses_connections_and_cache_without_cross_request_clients(client, monkeypatch):
    from app import providers
    with db.session() as session:
        db.set_setting(session, "providers", {"tmdb_token": "fixture-token"})
    clients = []
    real_client = providers.client
    def tracked_client():
        http = real_client()
        clients.append(http)
        return http
    monkeypatch.setattr(providers, "client", tracked_client)
    for identity in (501, 502):
        respx.get(f"https://api.themoviedb.org/3/tv/{identity}").respond(200, json={
            "id": identity, "name": f"作品{identity}", "seasons": [{"season_number": n} for n in range(1, 5)]})
        for n in range(1, 5):
            respx.get(f"https://api.themoviedb.org/3/tv/{identity}/season/{n}").respond(200, json={
                "id": n, "season_number": n, "episodes": [{"id": n, "season_number": n, "episode_number": 1, "name": "第一集"}]})
    results = await asyncio.gather(TMDB().detail("501"), TMDB().detail("502"))
    assert all(len(result["episodes"]) == 4 for result in results)
    assert len(clients) == 2 and all(http.is_closed for http in clients)
    assert await TMDB().detail("501") == results[0]
    assert len(clients) == 2  # A warm detail should not open even one unused pool.


@respx.mock
async def test_bangumi_episodes_and_related_overlap_and_keep_episode_pagination(client):
    respx.get("https://api.bgm.tv/v0/subjects/501").respond(200, json={"id": 501, "name": "番剧"})
    episodes_started, related_started = asyncio.Event(), asyncio.Event()
    async def episodes(request):
        offset = int(request.url.params["offset"])
        if not offset:
            episodes_started.set()
            await asyncio.wait_for(related_started.wait(), 1)
        return httpx.Response(200, json={"total": 2, "data": [{"id": offset + 1, "sort": offset + 1, "type": 0}]})
    async def related(request):
        related_started.set()
        await asyncio.wait_for(episodes_started.wait(), 1)
        return httpx.Response(503)
    respx.get("https://api.bgm.tv/v0/episodes").mock(side_effect=episodes)
    respx.get("https://api.bgm.tv/v0/subjects/501/subjects").mock(side_effect=related)
    result = await Bangumi().detail("501")
    assert [episode["number"] for episode in result["source_episodes"]] == [1, 2]
    assert result["related_warning"] == "关联作品暂时无法获取"


def test_download_preview_does_not_read_media_probe_json(client, media_fixture):
    from app.schemas import WebsiteInput
    from app.websites import availability
    with db.session() as session:
        session.get(MediaFile, media_fixture["file_id"]).media_info = {"raw": "large" * 10000}
    reads = []
    def record(_, __, statement, ___, ____, _____):
        reads.append(statement)
    event.listen(db.engine, "before_cursor_execute", record)
    try:
        with db.session() as session:
            entries = availability(session, WebsiteInput(work_id=media_fixture["work_id"],
                library_id=media_fixture["library_id"], rule_id="test", source="https://source.test", season=1),
                [{"state": "missing", "episode": 1}, {"state": "missing", "episode": 2}])
    finally:
        event.remove(db.engine, "before_cursor_execute", record)
    assert [entry["state"] for entry in entries] == ["collected", "missing"]
    assert not any("media_files.media_info" in statement for statement in reads)
