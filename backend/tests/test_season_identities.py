from unittest.mock import AsyncMock

from sqlalchemy import select

from app.db import get_setting, session, set_setting
from app.identities import grouping_matches
from app.models import Episode, ExternalIdentity, Season, Work
from app.providers import PROVIDERS, save_metadata
from app.websites import refresh_pending_metadata


def subject(identity, related=None, count=2):
    return {"provider": "bangumi", "external_id": str(identity), "external_ids": {"bangumi": str(identity)},
        "kind": "tv", "title": f"条目 {identity}", "related": related or [], "episode_count": count,
        "source_episodes": [{"id": f"{identity}{n}", "number": n, "type": 0, "title": f"来源分集 {n}",
            "air_date": "2020-01-01"} for n in range(1, count + 1)]}


def link(identity, relation="续集"):
    return {"provider": "bangumi", "external_id": str(identity), "relation": relation, "title": "续作"}


def test_two_seasons_keep_independent_ids_and_work_metadata(client, media_fixture):
    identity = media_fixture["work_id"]
    with session() as db:
        save_metadata(db, subject(100, [link(200)]), identity, target_season=1)
        save_metadata(db, subject(200, [link(100, "前传")]), identity, target_season=2)
    work = client.get(f"/api/v1/works/{identity}").json()
    assert work["title"] == "测试番剧" and work["metadata_source"]["provider"] == "tmdb"
    assert work["external_ids"] == {"tmdb": "123"}
    seasons = {s["number"]: s for s in work["seasons"]}
    assert seasons[1]["external_ids"] == {"tmdb": "321", "bangumi": "100"}
    assert seasons[2]["external_ids"] == {"bangumi": "200"}
    assert seasons[1]["id"] != seasons[2]["id"]
    first = next(e for e in work["episodes"] if e["season"] == 1 and e["number"] == 1)
    assert first["external_ids"] == {"tmdb": "456", "bangumi": "1001"}
    assert first["title"] == "相遇"
    assert set(work["season_sources"]) == {"1", "2"}


async def test_refresh_all_bangumi_seasons_and_preserve_completion(client, monkeypatch):
    with session() as db:
        work = save_metadata(db, subject(100, [link(200)]), target_season=1)
        identity = work.id
        save_metadata(db, subject(200), identity, target_season=2)
        first_id = db.scalar(select(Season.id).where(Season.work_id == identity, Season.number == 1))
        assert get_setting(db, "airing:" + identity)["1"]["ended"]
        assert get_setting(db, "airing:" + identity)["2"]["ended"]
    remote = AsyncMock()
    remote.detail.side_effect = lambda external_id, kind: subject(external_id, count=3)
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    await refresh_pending_metadata(identity)
    assert {call.args[0] for call in remote.detail.call_args_list} == {"100", "200"}
    work = client.get(f"/api/v1/works/{identity}").json()
    assert work["title"] == "条目 100"
    assert {(e["season"], e["number"]) for e in work["episodes"]} == {(s, n) for s in (1, 2) for n in (1, 2, 3)}
    assert next(s["id"] for s in work["seasons"] if s["number"] == 1) == first_id


def test_discovery_recognizes_related_season_and_repeat_import(client, monkeypatch):
    with session() as db:
        identity = save_metadata(db, subject(100, [link(200), link(300, "番外篇")]), target_season=1).id
    remote = AsyncMock()
    remote.detail.side_effect = lambda identity, kind: subject(identity, [link(100, "前传")])
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    monkeypatch.setattr("app.main.Bangumi.discover", AsyncMock(return_value=[subject(100), subject(200), subject(300)]))
    monkeypatch.setattr("app.main.Bangumi.related", AsyncMock(return_value={"related": []}))
    items = client.get("/api/v1/discover").json()
    assert items[0]["work_id"] == identity
    assert items[1]["work_id"] is None and items[1]["group_matches"][0]["work_id"] == identity
    assert items[2]["group_matches"] == []
    detail = client.get("/api/v1/metadata/bangumi/200").json()
    assert detail["group_matches"][0]["work_id"] == identity
    payload = {"provider": "bangumi", "external_id": "200", "kind": "tv", "season": 2}
    assert client.post("/api/v1/metadata/import", json=payload).status_code == 400
    assert client.post("/api/v1/metadata/import", json={**payload, "work_id": identity}).status_code == 200
    assert client.post("/api/v1/metadata/import", json=payload).json()["id"] == identity
    assert client.get("/api/v1/discover").json()[1]["work_id"] == identity
    with session() as db:
        assert len(list(db.scalars(select(Work)))) == 1


def test_conflicting_season_binding_rolls_back(client, monkeypatch):
    with session() as db:
        identity = save_metadata(db, subject(100), target_season=1).id
    remote = AsyncMock()
    remote.detail.return_value = subject(100)
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    assert client.post("/api/v1/metadata/import", json={"provider": "bangumi", "external_id": "100",
        "work_id": identity, "season": 2}).status_code == 400
    with session() as db:
        assert [s.number for s in db.scalars(select(Season))] == [1]
        assert db.get(Work, identity).title == "条目 100"


def test_legacy_season_ids_are_recognized_and_upgraded(client, media_fixture):
    identity = media_fixture["work_id"]
    with session() as db:
        first = db.scalar(select(Season).where(Season.work_id == identity))
        first.external_ids = {**first.external_ids, "bangumi": "100"}
        db.add(ExternalIdentity(work_id=identity, provider="bangumi", kind="tv", external_id="200"))
        db.add(Season(work_id=identity, number=2, external_ids={"bangumi": "200"}))
        set_setting(db, "metadata_source:" + identity, {"provider": "tmdb"})
        for external in (100, 200):
            assert grouping_matches(db, subject(external))[0]["work_id"] == identity
            save_metadata(db, subject(external), identity, target_season=external // 100)
        assert not db.scalar(select(ExternalIdentity).where(ExternalIdentity.provider == "bangumi", ExternalIdentity.scope == "work"))


def test_tmdb_refresh_merges_season_and_episode_ids(client, media_fixture):
    identity = media_fixture["work_id"]
    with session() as db:
        save_metadata(db, subject(100), identity, target_season=1)
        save_metadata(db, {"provider": "tmdb", "kind": "tv", "title": "整部作品", "external_ids": {"tmdb": "123"},
            "seasons": [{"number": 1, "title": "第一季", "external_ids": {"tmdb": "321"}}],
            "episodes": [{"season": 1, "number": 1, "title": "TMDB 分集", "external_ids": {"tmdb": "456"}}]}, identity, refresh=True)
        assert db.scalar(select(Season).where(Season.work_id == identity)).external_ids == {"tmdb": "321", "bangumi": "100"}
        assert db.scalar(select(Episode).where(Episode.work_id == identity, Episode.number == 1)).external_ids == {"tmdb": "456", "bangumi": "1001"}


def test_identical_titles_and_spin_offs_are_not_series_evidence(client):
    with session() as db:
        save_metadata(db, subject(100), target_season=1)
        other = subject(200, [link(100, "番外篇")])
        other["title"] = "条目 100"
        assert grouping_matches(db, other) == []


def test_shared_sequel_connects_unimported_intermediate_season(client):
    with session() as db:
        identity = save_metadata(db, subject(100, [link(200)]), target_season=1).id
        matches = grouping_matches(db, subject(300, [link(200, "前传")]))
        assert len(matches) == 1 and matches[0]["work_id"] == identity and not matches[0]["exact"]


async def test_inflight_refresh_cannot_restore_replaced_binding(client, monkeypatch):
    with session() as db:
        identity = save_metadata(db, subject(100), target_season=1).id
    async def detail(external_id, kind):
        with session() as db:
            save_metadata(db, subject(200), identity, target_season=1)
        return subject(100)
    remote = AsyncMock()
    remote.detail.side_effect = detail
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    assert await refresh_pending_metadata(identity) == {"updated": 0}
    with session() as db:
        assert db.scalar(select(Season)).external_ids == {"bangumi": "200"}


def test_discovery_fetches_missing_relations_without_guessing_titles(client, monkeypatch):
    with session() as db:
        identity = save_metadata(db, subject(100), target_season=1).id
    monkeypatch.setattr("app.main.Bangumi.discover", AsyncMock(return_value=[subject(200)]))
    remote = AsyncMock(return_value={"related": [link(100, "前传")]})
    monkeypatch.setattr("app.main.Bangumi.related", remote)
    item = client.get("/api/v1/discover").json()[0]
    assert item["group_matches"][0]["work_id"] == identity and item["work_id"] is None
    remote.assert_awaited_once_with("200")
    remote.return_value = {"related_warning": "关联作品暂时无法获取"}
    monkeypatch.setattr("app.main.Bangumi.discover", AsyncMock(return_value=[subject(300)]))
    item = client.get("/api/v1/discover").json()[0]
    assert not item["group_matches"] and item["related_warning"]


def test_replacing_legacy_binding_removes_old_identity(client, media_fixture):
    identity = media_fixture["work_id"]
    with session() as db:
        first = db.scalar(select(Season).where(Season.work_id == identity))
        first.external_ids = {**first.external_ids, "bangumi": "100"}
        db.add(ExternalIdentity(work_id=identity, provider="bangumi", kind="tv", external_id="100"))
        save_metadata(db, subject(200), identity, target_season=1)
        assert grouping_matches(db, subject(100)) == []
        assert grouping_matches(db, subject(200))[0]["work_id"] == identity


async def test_scan_recognizes_scoped_season_nfo(client, media_fixture, monkeypatch):
    from app.media import scan_library
    from app.models import MediaFile
    identity = media_fixture["work_id"]
    with session() as db:
        save_metadata(db, subject(100), identity, target_season=1)
    folder = media_fixture["destination"] / "另一名称" / "Season 01"
    folder.mkdir(parents=True)
    (folder / "Show S01E01.mkv").write_bytes(b"fixture-video")
    (folder / "season.nfo").write_text('<season><uniqueid type="bangumi">100</uniqueid></season>', encoding="utf-8")
    monkeypatch.setattr("app.media.probe", AsyncMock(return_value={}))
    await scan_library(media_fixture["library_id"], lambda *_: None)
    with session() as db:
        media = db.scalar(select(MediaFile).where(MediaFile.path == str(folder / "Show S01E01.mkv")))
        assert media.work_id == identity and media.season == 1


async def test_source_collection_binds_new_subject_to_existing_work(client, media_fixture, monkeypatch):
    from app.models import Rule
    from app.schemas import SourceCollectInput
    from app.source_library import collect_source
    identity = media_fixture["work_id"]
    with session() as db:
        save_metadata(db, subject(100), identity, target_season=1)
        rule = Rule(name="来源", document={"name": "来源", "provider": "maccms", "baseURL": "https://source.test/api"})
        db.add(rule)
        db.flush()
        rule_id = rule.id
    remote = AsyncMock()
    remote.detail.return_value = subject(200)
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    monkeypatch.setattr("app.vod.MacCMSProvider.chapters", AsyncMock(return_value=[{"name": "高清", "episodes": []}]))
    data = SourceCollectInput(rule_id=rule_id, source="https://source.test/api?ids=2", work_id=identity,
        library_id=media_fixture["library_id"], kind="tv", provider="bangumi", external_id="200", season=2)
    assert await collect_source(data) == identity
    with session() as db:
        assert grouping_matches(db, subject(200))[0]["season"] == 2
        assert db.get(Work, identity).title == "测试番剧"
    assert await collect_source(data) == identity
    remote.detail.assert_awaited_once()
