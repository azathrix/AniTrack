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
    assert item["grouping_pending"] and not item["group_matches"]
    remote.assert_not_awaited()
    item = client.post("/api/v1/discover/associations", json={"ids": ["200"]}).json()[0]
    assert item["group_matches"][0]["work_id"] == identity and item["work_id"] is None
    remote.assert_awaited_once_with("200")
    remote.return_value = {"related_warning": "关联作品暂时无法获取"}
    monkeypatch.setattr("app.main.Bangumi.discover", AsyncMock(return_value=[subject(300)]))
    item = client.post("/api/v1/discover/associations", json={"ids": ["300"]}).json()[0]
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



def test_rebinding_removes_unreferenced_old_episodes(client):
    with session() as db:
        identity = save_metadata(db, subject(100, count=24), target_season=1).id
        save_metadata(db, subject(200, count=12), identity, target_season=1)
        episodes = list(db.scalars(select(Episode).where(Episode.work_id == identity)))
        assert [e.number for e in episodes] == list(range(1, 13))
        assert not grouping_matches(db, subject(100))
    work = client.get(f"/api/v1/works/{identity}").json()
    assert work["total"] == 12 and work["missing"] == 12


def test_rebinding_preserves_files_manual_mappings_and_other_provider_ids(client, media_fixture):
    from app.models import EpisodeMapping, MediaFile
    identity = media_fixture["work_id"]
    with session() as db:
        save_metadata(db, subject(100, count=24), identity, target_season=1)
        db.get(MediaFile, media_fixture["file_id"]).episode = 20
        db.add(EpisodeMapping(work_id=identity, source="absolute", source_episode="23", season=1, episode=23))
        other = db.scalar(select(Episode).where(Episode.work_id == identity, Episode.number == 22))
        other.external_ids = {**other.external_ids, "tmdb": "222"}
        save_metadata(db, subject(200, count=12), identity, target_season=1)
        episodes = {e.number: e for e in db.scalars(select(Episode).where(Episode.work_id == identity))}
        assert set(episodes) == set(range(1, 13)) | {20, 22, 23}
        assert episodes[22].external_ids == {"tmdb": "222"}
        assert db.get(MediaFile, media_fixture["file_id"]).episode == 20
        assert db.scalar(select(EpisodeMapping)).episode == 23


def test_related_failure_preserves_successful_season_relations(client, media_fixture):
    identity = media_fixture["work_id"]
    with session() as db:
        save_metadata(db, subject(100, [link(200)]), identity, target_season=2)
        metadata = subject(100)
        del metadata["related"]
        metadata["related_warning"] = "关联请求失败"
        save_metadata(db, metadata, identity, refresh=True, target_season=2)
        assert grouping_matches(db, subject(200))[0]["work_id"] == identity
        # A successful empty response still removes a relation that the provider removed.
        save_metadata(db, subject(100), identity, refresh=True, target_season=2)
        assert not grouping_matches(db, subject(200))


async def test_one_failed_season_does_not_block_successful_updates(client, monkeypatch):
    with session() as db:
        identity = save_metadata(db, subject(100), target_season=1).id
        save_metadata(db, subject(200), identity, target_season=2)
    remote = AsyncMock()
    def result(external_id, kind):
        if external_id == "200":
            raise RuntimeError("第二季暂时不可用")
        return subject(100, count=3)
    remote.detail.side_effect = result
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    await refresh_pending_metadata(identity)
    with session() as db:
        assert len(list(db.scalars(select(Episode).where(Episode.work_id == identity, Episode.season == 1)))) == 3
        status = get_setting(db, "metadata_refresh:" + identity)
        assert status["sources"]["bangumi:100"]["updated_at"]
        assert status["sources"]["bangumi:200"]["error"] == "第二季暂时不可用"
        assert "第二季暂时不可用" in status["error"]


async def test_all_refresh_failures_preserve_last_success_timestamp(client, monkeypatch):
    import pytest
    with session() as db:
        identity = save_metadata(db, subject(100), target_season=1).id
        set_setting(db, "metadata_refresh:" + identity, {"updated_at": "previous success"})
    remote = AsyncMock()
    remote.detail.side_effect = RuntimeError("离线")
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    with pytest.raises(ValueError, match="离线"):
        await refresh_pending_metadata(identity)
    with session() as db:
        status = get_setting(db, "metadata_refresh:" + identity)
        assert status["updated_at"] == "previous success" and status["sources"]["bangumi:100"]["error"]


async def test_multipart_season_refresh_and_replacement_preserve_other_parts(client, monkeypatch):
    from app.identities import bangumi_bindings
    with session() as db:
        identity = save_metadata(db, subject(100), target_season=1).id
        local_id = db.scalar(select(Season.id).where(Season.work_id == identity))
        save_metadata(db, subject(200), identity, target_season=1, binding_mode="add", episode_offset=2)
        assert set(bangumi_bindings(db, identity)) == {"100", "200"}
        assert grouping_matches(db, subject(200))[0]["season"] == 1
        assert db.get(Work, identity).title == "条目 100"
    remote = AsyncMock()
    remote.detail.side_effect = lambda external_id, kind: subject(external_id)
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    await refresh_pending_metadata(identity)
    assert {c.args[0] for c in remote.detail.call_args_list} == {"100", "200"}
    with session() as db:
        eps = list(db.scalars(select(Episode).where(Episode.work_id == identity).order_by(Episode.number)))
        assert [(e.number, e.external_ids["bangumi"]) for e in eps] == [(1, "1001"), (2, "1002"), (3, "2001"), (4, "2002")]
        save_metadata(db, subject(300, count=1), identity, target_season=1, replace_subject="200")
        assert set(bangumi_bindings(db, identity)) == {"100", "300"}
        assert bangumi_bindings(db, identity)["300"]["episode_offset"] == 2
        assert db.scalar(select(Season.id).where(Season.work_id == identity)) == local_id
        assert len(list(db.scalars(select(Episode).where(Episode.work_id == identity)))) == 3
        assert not grouping_matches(db, subject(200))


def test_multipart_overlap_is_rejected_without_changing_binding(client, monkeypatch):
    from app.identities import bangumi_bindings
    with session() as db:
        identity = save_metadata(db, subject(100), target_season=1).id
    remote = AsyncMock()
    remote.detail.return_value = subject(200)
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    response = client.post("/api/v1/metadata/import", json={"provider": "bangumi", "external_id": "200", "work_id": identity,
        "season": 1, "binding_mode": "add", "episode_offset": 1})
    assert response.status_code == 400 and "重叠" in response.json()["detail"]
    with session() as db:
        assert set(bangumi_bindings(db, identity)) == {"100"}
        assert len(list(db.scalars(select(Episode).where(Episode.work_id == identity)))) == 2


def test_cross_provider_candidates_require_confirmation_and_keep_exact_status(client, media_fixture, monkeypatch):
    identity = media_fixture["work_id"]
    candidate = {**subject(100), "title": "测试番剧", "year": 2026}
    remote = AsyncMock()
    remote.detail.return_value = candidate
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    matches = client.get("/api/v1/metadata/bangumi/100").json()["group_matches"]
    assert matches[0]["candidate"] and not matches[0]["exact"] and matches[0]["work_id"] == identity
    payload = {"provider": "bangumi", "external_id": "100", "season": 1, "binding_mode": "add"}
    assert client.post("/api/v1/metadata/import", json=payload).status_code == 400
    assert client.post("/api/v1/metadata/import", json={**payload, "work_id": identity}).status_code == 200
    with session() as db:
        assert grouping_matches(db, candidate)[0]["exact"]
        unrelated = {**subject(300), "title": "测试番剧", "year": 1990}
        assert not grouping_matches(db, unrelated)


def test_cross_provider_user_can_confirm_a_distinct_same_title_work(client, media_fixture, monkeypatch):
    remote = AsyncMock()
    remote.detail.return_value = {**subject(100), "title": "测试番剧", "year": 2026}
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    result = client.post("/api/v1/metadata/import", json={"provider": "bangumi", "external_id": "100", "season": 1, "allow_new": True})
    assert result.status_code == 200 and result.json()["id"] != media_fixture["work_id"]


def test_discovery_associations_limit_is_validated(client):
    assert client.post("/api/v1/discover/associations", json={"ids": [str(n) for n in range(25)]}).status_code == 400
    assert client.post("/api/v1/discover/associations", json={"ids": ["not-an-id"]}).status_code == 400



def test_cross_provider_second_season_uses_season_year(client, media_fixture):
    with session() as db:
        work = db.get(Work, media_fixture["work_id"])
        work.original_title, work.year = "Sword Story", 2022
        db.add(Season(work_id=work.id, number=2, external_ids={"tmdb": "987"}))
        db.add(Episode(work_id=work.id, season=2, number=1, air_date="2026-01-01"))
        matches = grouping_matches(db, {**subject(100, count=1), "original_title": "Sword Story Season 2", "year": 2026})
        assert len(matches) == 1 and matches[0]["candidate"] and matches[0]["season"] == 2


def test_reverse_cross_provider_link_preserves_bangumi_binding(client, monkeypatch):
    with session() as db:
        identity = save_metadata(db, {**subject(100), "title": "Same Story", "year": 2020}, target_season=1).id
    detail = {"provider": "tmdb", "external_id": "200", "external_ids": {"tmdb": "200"}, "kind": "tv",
        "title": "Same Story", "year": 2020, "seasons": [{"number": 1, "external_ids": {"tmdb": "201"}}], "episodes": []}
    remote = AsyncMock()
    remote.detail.return_value = detail
    monkeypatch.setitem(PROVIDERS, "tmdb", lambda: remote)
    assert client.get("/api/v1/metadata/tmdb/200").json()["group_matches"][0]["candidate"]
    response = client.post("/api/v1/metadata/import", json={"provider": "tmdb", "external_id": "200", "work_id": identity})
    assert response.status_code == 200 and response.json()["id"] == identity
    with session() as db:
        assert db.scalar(select(Season).where(Season.work_id == identity)).external_ids == {"bangumi": "100", "tmdb": "201"}


async def test_refresh_keeps_success_for_other_season_when_one_is_rebound(client, monkeypatch):
    with session() as db:
        identity = save_metadata(db, subject(100), target_season=1).id
        save_metadata(db, subject(200), identity, target_season=2)
    async def detail(external_id, kind):
        if external_id == "100":
            with session() as db:
                save_metadata(db, subject(300), identity, target_season=2)
        return subject(external_id, count=3)
    remote = AsyncMock()
    remote.detail.side_effect = detail
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    await refresh_pending_metadata(identity)
    with session() as db:
        assert len(list(db.scalars(select(Episode).where(Episode.work_id == identity, Episode.season == 1)))) == 3
        assert db.scalar(select(Season).where(Season.work_id == identity, Season.number == 2)).external_ids["bangumi"] == "300"


def test_rebinding_preserves_watch_history(client):
    from app.models import WatchProgress
    with session() as db:
        identity = save_metadata(db, subject(100, count=3), target_season=1).id
        history = WatchProgress(key="key", context="context", media_key="episode3", position=80, duration=100,
            selection={"work_id": identity, "season": 1, "episodeKey": "opaque-third-episode"}, client_session="test", sequence=1)
        db.add(history)
        db.flush()
        history_id = history.id
        save_metadata(db, subject(200, count=2), identity, target_season=1)
        assert db.get(WatchProgress, history_id).position == 80
        assert db.scalar(select(Episode).where(Episode.work_id == identity, Episode.number == 3))


async def test_source_collection_saves_confirmed_reverse_cross_provider_link(client, media_fixture, monkeypatch):
    from app.models import Rule
    from app.schemas import SourceCollectInput
    from app.source_library import collect_source
    with session() as db:
        identity = save_metadata(db, subject(100), library_id=media_fixture["library_id"], target_season=1).id
        rule = Rule(name="来源", document={"name": "来源", "provider": "maccms", "baseURL": "https://source.test/api"})
        db.add(rule)
        db.flush()
        rule_id = rule.id
    remote = AsyncMock()
    remote.detail.return_value = {"provider": "tmdb", "external_id": "200", "external_ids": {"tmdb": "200"},
        "kind": "tv", "title": "条目 100", "seasons": [], "episodes": []}
    monkeypatch.setitem(PROVIDERS, "tmdb", lambda: remote)
    monkeypatch.setattr("app.vod.MacCMSProvider.chapters", AsyncMock(return_value=[{"name": "高清", "episodes": []}]))
    data = SourceCollectInput(rule_id=rule_id, source="https://source.test/api?ids=2", work_id=identity,
        library_id=media_fixture["library_id"], kind="tv", provider="tmdb", external_id="200", season=1)
    assert await collect_source(data) == identity
    with session() as db:
        assert grouping_matches(db, {"provider": "tmdb", "kind": "tv", "external_id": "200"})[0]["work_id"] == identity
        assert grouping_matches(db, subject(100))[0]["work_id"] == identity


def test_appending_to_legacy_season_preserves_untracked_first_part(client, media_fixture):
    identity = media_fixture["work_id"]
    with session() as db:
        season = db.scalar(select(Season).where(Season.work_id == identity))
        season.external_ids = {**season.external_ids, "bangumi": "100"}
        episode = db.scalar(select(Episode).where(Episode.work_id == identity, Episode.number == 1))
        episode.external_ids = {"bangumi": "1001"}
        save_metadata(db, subject(200), identity, target_season=1, binding_mode="add", episode_offset=4)
        assert episode.external_ids == {"bangumi": "1001"}
        assert grouping_matches(db, subject(100))[0]["season"] == 1
