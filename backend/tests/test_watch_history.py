from sqlalchemy import select

from app import db
from app.models import WatchProgress
from test_progress_pagination_maintenance import progress, save_progress


def test_history_groups_by_work_and_pages_latest_records(client):
    for number in range(7):
        for episode in [1, 2]:
            result = save_progress(client,
                context=f"anitrick:watch:subject-{number}", media_key=f"episode-{episode}",
                selection={"mode": "website", "title": f"未入库作品{number}", "poster": "https://example.org/poster.jpg",
                           "source": {"rule_id": "r", "source": "https://example.org/show", "rule_name": "来源"},
                           "episodeKey": f"episode-{episode}", "episode_title": f"第{episode}集"})
            assert result.status_code == 200
    first = client.get("/api/v1/playback/history").json()
    second = client.get("/api/v1/playback/history?page=2").json()
    assert first["total"] == 7 and len(first["items"]) == 5 and len(second["items"]) == 2
    assert first["items"][0]["title"] == "未入库作品6"
    assert all(row["episode_title"] == "第2集" for row in first["items"] + second["items"])
    assert not ({r["context"] for r in first["items"]} & {r["context"] for r in second["items"]})
    assert first["items"][0]["poster"] == "https://example.org/poster.jpg"
    assert client.get("/api/v1/playback/history?page=99").json()["page"] == 2


def test_legacy_history_uses_library_metadata_and_clear_preserves_media(client, media_fixture):
    context = "anitrick:watch:" + media_fixture["work_id"]
    for key in [media_fixture["file_id"], "another-file"]:
        save_progress(client, context=context, media_key=key)
    save_progress(client, context=context, media_key=media_fixture["file_id"],
        client_session="reopened-player", sequence=2)
    item = client.get("/api/v1/playback/history").json()["items"][0]
    assert item["title"] == "测试番剧" and item["work_id"] == media_fixture["work_id"]
    assert item["episode_title"] == "第 1 集" and item["source"] == "本地"
    assert client.post("/api/v1/playback/history/cleanup", json={}).status_code == 400
    assert client.post("/api/v1/playback/history/cleanup", json={"all": True, "contexts": [context]}).status_code == 400
    result = client.post("/api/v1/playback/history/cleanup", json={"contexts": [context]}).json()
    assert result["cleared"] == 2
    assert client.get("/api/v1/playback/progress", params={"context": context}).json() is None
    assert client.get("/api/v1/playback/history").json()["total"] == 0
    assert media_fixture["source"].exists()
    assert len(client.get("/api/v1/works/" + media_fixture["work_id"]).json()["files"]) == 1


def test_history_cleanup_scopes_and_auth(client):
    for context in ["first", "other"]:
        client.post("/api/v1/playback/progress", json=progress(context=context))
    client.post("/api/v1/playback/history/cleanup", json={"contexts": ["first"]})
    with db.session() as session:
        assert list(session.scalars(select(WatchProgress.context))) == ["other"]
    assert client.post("/api/v1/playback/history/cleanup", json={"all": True}).json()["cleared"] == 1
    assert client.post("/api/v1/playback/history/cleanup", json={"all": True}).json()["cleared"] == 0
    client.cookies.clear()
    assert client.get("/api/v1/playback/history").status_code == 401
    assert client.post("/api/v1/playback/history/cleanup", json={"all": True}).status_code == 401
