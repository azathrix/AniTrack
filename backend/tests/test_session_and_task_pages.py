import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import select

from app import db
from app.models import WatchProgress
from test_progress_pagination_maintenance import progress


def test_upgrade_preserves_old_progress_and_backs_up_database(environment):
    directory = environment / "config"
    directory.mkdir()
    database = directory / "anitrick.db"
    migration = Config()
    migration.set_main_option("script_location", str(Path(__file__).parents[1] / "app" / "migrations"))
    migration.set_main_option("sqlalchemy.url", f"sqlite:///{database.as_posix()}")
    command.upgrade(migration, "0004")
    with sqlite3.connect(database) as connection:
        connection.execute("""INSERT INTO watch_progress
            (id, created_at, key, context, media_key, position, duration, completed, selection, client_session, sequence, updated_at)
            VALUES ('old', '2026-01-01', 'old-key', 'work:a', 'file:a', 500, 1200, 0, '{}', 'old-player', 3, '2026-01-01')""")
    db.init_db()
    with db.session() as session:
        assert session.get(WatchProgress, "old").position == 500
    backups = list((directory / "backups").glob("*.db"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as connection:
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone() == ("0004",)
        assert connection.execute("SELECT position FROM watch_progress").fetchone() == (500,)


def start(client, name, media_key="file:a"):
    response = client.post("/api/v1/playback/progress/session",
        json={"context": "work:a", "media_key": media_key, "client_session": name})
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


def save(client, name, session_id, position, sequence=1, **extra):
    response = client.post("/api/v1/playback/progress", json=progress(
        client_session=name, session_id=session_id, position=position, sequence=sequence, **extra))
    assert response.status_code == 200, response.text
    return response.json()["accepted"]


def test_new_player_rejects_old_tab_and_allows_seek_backwards(client):
    old = start(client, "old")
    assert save(client, "old", old, 100, sequence=10)
    new = start(client, "new")
    assert new > old
    assert save(client, "new", new, 500)
    db.engine.dispose()  # Ordering survives new connections/service restarts.
    assert not save(client, "old", old, 110, sequence=11)
    delayed_legacy = client.post("/api/v1/playback/progress",
        json=progress(client_session="unregistered-old-tab", position=120, sequence=99)).json()
    assert not delayed_legacy["accepted"]
    assert start(client, "old") == old  # A delayed duplicate start cannot reactivate it.
    assert not save(client, "old", old, 120, sequence=12)
    assert not save(client, "old", new, 120, sequence=13)
    assert client.get("/api/v1/playback/progress?context=work:a").json()["position"] == 500
    assert save(client, "new", new, 42, sequence=3)
    assert not save(client, "new", new, 900, sequence=2)
    assert client.get("/api/v1/playback/progress?context=work:a").json()["position"] == 42


def test_old_episode_cannot_reorder_continue_watching_or_restore_cleared_history(client):
    first = start(client, "first")
    save(client, "first", first, 100)
    second = start(client, "second", "file:b")
    assert save(client, "second", second, 200, media_key="file:b")
    assert not save(client, "first", first, 105, sequence=2)
    assert client.get("/api/v1/playback/progress?context=work:a").json()["media_key"] == "file:b"
    assert client.post("/api/v1/playback/history/cleanup", json={"all": True}).json()["cleared"] == 2
    assert not save(client, "second", second, 205, sequence=2, media_key="file:b")
    assert client.get("/api/v1/playback/history").json()["total"] == 0
    reopened = start(client, "reopened")
    assert save(client, "reopened", reopened, 10)
    with db.session() as session:
        assert len(list(session.scalars(select(WatchProgress)))) == 1


def test_registration_recovery_fences_dropped_requests_and_history_cleanup(client):
    first = start(client, "existing")
    snapshot = client.get("/api/v1/playback/progress/state?context=work:a").json()
    assert snapshot["generation"] == first
    data = {"context": "work:a", "media_key": "file:a", "client_session": "offline",
        "expected_session": first}
    recovered = client.post("/api/v1/playback/progress/session", json=data).json()
    assert recovered["accepted"]
    assert save(client, "offline", recovered["session_id"], 120)
    newer = start(client, "newer")
    # The server committed the first request, but the browser lost the response.
    duplicate = client.post("/api/v1/playback/progress/session", json=data).json()
    assert duplicate["session_id"] == recovered["session_id"] and not duplicate["accepted"]
    # The original request never reached the server at all.
    dropped = client.post("/api/v1/playback/progress/session", json={**data, "client_session": "never-arrived"}).json()
    assert dropped["session_id"] is None and not dropped["accepted"]
    assert save(client, "newer", newer, 250)
    client.post("/api/v1/playback/history/cleanup", json={"all": True})
    cleared = client.post("/api/v1/playback/progress/session",
        json={**data, "client_session": "before-cleanup", "expected_session": newer}).json()
    assert not cleared["accepted"]
    assert client.get("/api/v1/playback/history").json()["total"] == 0
    snapshot = client.get("/api/v1/playback/progress/state?context=work:a").json()
    fresh = client.post("/api/v1/playback/progress/session",
        json={**data, "client_session": "after-cleanup", "expected_session": snapshot["generation"]}).json()
    assert fresh["accepted"]
    assert save(client, "after-cleanup", fresh["session_id"], 10)
