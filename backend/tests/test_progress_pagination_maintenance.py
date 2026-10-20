import pytest
from sqlalchemy import select

from app import db
from app.models import WatchProgress


def progress(**changes):
    return {"context": "work:a", "media_key": "file:a", "position": 42.5, "duration": 1200,
            "selection": {"mode": "local", "season": 2, "episodeKey": "file:a", "page": 1},
            "client_session": "player-" + changes.get("media_key", "a"), "sequence": 1, **changes}


def save_progress(client, **changes):
    data = progress(**changes)
    started = client.post("/api/v1/playback/progress/session",
        json={key: data[key] for key in ("context", "media_key", "client_session")})
    assert started.status_code == 200
    return client.post("/api/v1/playback/progress", json={**data, "session_id": started.json()["session_id"]})


def test_progress_survives_connections_and_ignores_out_of_order_updates(client):
    assert client.get("/api/v1/playback/progress", params={"context": "work:a"}).json() is None
    assert client.post("/api/v1/playback/progress", json=progress(sequence=3, position=300)).status_code == 200
    assert client.post("/api/v1/playback/progress", json=progress(sequence=2, position=900)).status_code == 200
    db.engine.dispose()
    saved = client.get("/api/v1/playback/progress", params={"context": "work:a"}).json()
    assert saved["position"] == 300 and saved["selection"]["season"] == 2
    assert save_progress(client, client_session="another-device", position=17).status_code == 200
    assert client.get("/api/v1/playback/progress", params={"context": "work:a"}).json()["position"] == 17
    with db.session() as session:
        assert len(list(session.scalars(select(WatchProgress)))) == 1


def test_progress_keeps_each_episode_and_latest_selection(client):
    client.post("/api/v1/playback/progress", json=progress())
    save_progress(client, media_key="file:b", position=1200, completed=True,
        selection={"mode": "website", "source": {"rule_id": "r", "source": "https://example.org/title"},
                   "episodeKey": "https://example.org/episode/2"})
    latest = client.get("/api/v1/playback/progress", params={"context": "work:a"}).json()
    assert latest["media_key"] == "file:b" and latest["completed"]
    assert client.get("/api/v1/playback/progress", params={"context": "work:a", "media_key": "file:a"}).json()["position"] == 42.5
    assert client.get("/api/v1/playback/progress", params={"context": "work:other"}).json() is None
    client.cookies.clear()
    assert client.get("/api/v1/playback/progress", params={"context": "work:a"}).status_code == 401


@pytest.mark.parametrize("changes", [{"position": -1}, {"duration": 0}, {"position": 1300}, {"sequence": 0}])
def test_progress_rejects_invalid_values(client, changes):
    assert client.post("/api/v1/playback/progress", json=progress(**changes)).status_code in {400, 422}
