from unittest.mock import AsyncMock

from sqlalchemy import select

from app.db import get_setting, session, set_setting
from app.models import Episode, Job, MediaFile, Subscription, Work
from app.providers import PROVIDERS, save_metadata
from app.websites import refresh_pending_metadata


def bangumi(episodes=2, title="来源标题"):
    return {"provider": "bangumi", "external_id": "98765", "external_ids": {"bangumi": "98765"},
        "kind": "tv", "title": title, "overview": "来源简介", "seasons": [], "episodes": [],
        "source_episodes": [{"id": str(100 + n), "number": n, "type": 0, "title": f"第{n}集", "air_date": "2026-01-01"}
            for n in range(1, episodes + 1)] + [
                {"id": "200", "number": 1, "type": 1, "title": "特别篇", "air_date": ""},
                {"id": "201", "number": 1.5, "type": 0, "title": "番外", "air_date": ""},
                {"id": "202", "number": 1, "type": 2, "title": "片头", "air_date": ""}]}


async def test_bangumi_only_import_refresh_and_manual_protection(client, media_fixture, monkeypatch):
    remote = AsyncMock()
    remote.detail.return_value = bangumi()
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    response = client.post("/api/v1/metadata/import", json={"provider": "bangumi", "external_id": "98765", "kind": "tv",
        "season": 2, "library_id": media_fixture["library_id"]})
    assert response.status_code == 200, response.text
    identity = response.json()["id"]
    work = client.get(f"/api/v1/works/{identity}").json()
    assert work["external_ids"] == {}
    assert work["seasons"][0]["external_ids"] == {"bangumi": "98765"}
    assert {(e["season"], e["number"]) for e in work["episodes"]} == {(2, 1), (2, 2)}
    assert any(e["type"] == 1 for e in work["season_sources"]["2"]["episodes"])
    assert work["metadata_source"]["provider"] == "bangumi"
    assert client.put(f"/api/v1/works/{identity}", json={"title": "人工标题"}).status_code == 200
    with session() as db:
        file = db.get(MediaFile, media_fixture["file_id"])
        file.work_id, file.season, file.episode, file.parsed = identity, 2, 8, {"manual_mapping": True}
    remote.detail.return_value = bangumi(3, "更新后的标题")
    await refresh_pending_metadata(identity)
    work = client.get(f"/api/v1/works/{identity}").json()
    assert work["title"] == "人工标题"
    assert any(e["season"] == 2 and e["number"] == 3 for e in work["episodes"])
    assert work["files"][0]["episode"] == 8 and work["metadata_refresh"]["updated_at"]
    assert client.post(f"/api/v1/works/{identity}/refresh").status_code == 200
    from app.jobs import schedule
    schedule()
    with session() as db:
        assert db.scalar(select(Job).where(Job.kind == "refresh_metadata"))
        # A second source cannot overwrite the selected source on a background refresh.
        save_metadata(db, {"provider": "tmdb", "kind": "tv", "title": "其他来源", "external_ids": {"tmdb": "555"},
            "seasons": [], "episodes": []}, identity, refresh=True)
        assert db.get(Work, identity).title == "人工标题"
        assert db.scalar(select(Episode).where(Episode.work_id == identity, Episode.number == 3))


async def test_legacy_work_preserves_existing_text(client, media_fixture, monkeypatch):
    remote = AsyncMock()
    remote.detail.return_value = {"provider": "tmdb", "kind": "tv", "title": "远端新标题", "external_ids": {"tmdb": "123"},
        "episodes": [{"season": 1, "number": 5, "title": "新增分集"}], "seasons": []}
    monkeypatch.setitem(PROVIDERS, "tmdb", lambda: remote)
    await refresh_pending_metadata(media_fixture["work_id"])
    with session() as db:
        assert db.get(Work, media_fixture["work_id"]).title == "测试番剧"
        assert get_setting(db, "metadata_source:" + media_fixture["work_id"])["legacy_protected"]
        assert db.scalar(select(Episode).where(Episode.work_id == media_fixture["work_id"], Episode.number == 5))


async def test_metadata_refresh_preserves_cancelled_completed_subscription(client, media_fixture, monkeypatch):
    remote = AsyncMock()
    remote.detail.return_value = {"provider": "tmdb", "kind": "tv", "title": "测试番剧", "external_ids": {"tmdb": "123"},
        "episodes": [], "seasons": []}
    monkeypatch.setitem(PROVIDERS, "tmdb", lambda: remote)
    monkeypatch.setattr("app.airing.season_airing", lambda *args: {"ended": True, "final_episode": 12})
    with session() as db:
        item = Subscription(kind="kazumi", work_id=media_fixture["work_id"], library_id=media_fixture["library_id"],
            enabled=False, baseline=12)
        db.add(item)
        db.flush()
        identity = item.id
        set_setting(db, "subscription_completed:" + identity, {"completed": True})
    assert client.post(f"/api/v1/subscriptions/{identity}/cancel").status_code == 200
    await refresh_pending_metadata(media_fixture["work_id"])
    result = next(item for item in client.get("/api/v1/subscriptions").json() if item["id"] == identity)
    assert result["cancelled"] and result["completed"] and not result["enabled"]
    with session() as db:
        assert db.scalar(select(Job).where(Job.kind == "subscription")) is None
