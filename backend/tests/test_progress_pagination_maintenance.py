from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app import db
from app.maintenance import prune_history
from app.models import DownloadTask, Job, WatchProgress, Work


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


def test_task_pages_keep_works_together_and_filter_before_paging(client):
    with db.session() as session:
        for w in range(7):
            work = Work(title=f"作品{w}", kind="tv")
            session.add(work)
            session.flush()
            for episode in range(23):
                session.add(DownloadTask(work_id=work.id, title=f"集{episode}", uri="https://example.org/video",
                    resource_key=f"download:{w}:{episode}", state="downloading" if w == 0 else "queued", speed=10 if w == 0 else 0))
                session.add(Job(kind="upscale", payload={"work_id": work.id, "file_id": f"file-{w}-{episode}",
                                                        "path": f"/media/{w}/{episode}.mkv", "height": 1080}))
    for endpoint in ["downloads", "upscale/tasks"]:
        first = client.get(f"/api/v1/{endpoint}?page=1").json()
        second = client.get(f"/api/v1/{endpoint}?page=2").json()
        assert first["total_works"] == second["total_works"] == 7
        assert len(first["items"]) == 5 * 20 and len(second["items"]) == 2 * 20
        assert all(group["total"] == 23 for group in first["groups"] + second["groups"])
        assert not ({item["work_id"] for item in first["items"]} & {item["work_id"] for item in second["items"]})
        assert client.get(f"/api/v1/{endpoint}?page=99").json()["page"] == 2
    filtered = client.get("/api/v1/downloads?page=99&status=downloading").json()
    assert filtered["page"] == 1 and len(filtered["items"]) == 20
    assert filtered["summary"] == {"downloading": 23, "speed": 230}
    assert len(client.get("/api/v1/downloads").json()) == 7 * 23


def test_retention_preserves_failures_recovery_and_dedupe(client):
    at = datetime(2026, 10, 16, tzinfo=timezone.utc)
    old = (at - timedelta(days=8)).isoformat()
    keep = []
    with db.session() as session:
        for kind in ["sync_downloads", "resource_search", "completion_preview"]:
            session.add(Job(kind=kind, state="completed", updated_at=old))
            for state in ["failed", "queued", "running"]:
                record = Job(kind=kind, state=state, updated_at=old)
                session.add(record)
                keep.append(record)
            record = Job(kind=kind, state="completed", updated_at=at.isoformat())
            session.add(record)
            keep.append(record)
        for kind in ["download", "organize", "upscale", "scan", "check_subscription"]:
            record = Job(kind=kind, state="completed", updated_at=old)
            session.add(record)
            keep.append(record)
        session.add(DownloadTask(resource_key="retained", title="test", uri="magnet:?xt=retained", cleaned_at=old))
        session.flush()
        expected = {row.id for row in keep}
    assert prune_history(at) == 3
    assert prune_history(at) == 0
    with db.session() as session:
        assert set(session.scalars(select(Job.id))) == expected
        assert session.scalar(select(DownloadTask.resource_key)) == "retained"
