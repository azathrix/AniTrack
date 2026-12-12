import pytest
from fastapi.testclient import TestClient

from app import db
from app.config import settings
from app.main import app, attempts


@pytest.fixture
def environment(tmp_path, monkeypatch, request):
    # Most tests install their own fixed rules. Defaults have dedicated startup
    # tests and must not add real external sites to unrelated search fixtures.
    if not request.node.get_closest_marker("bundled_rules"):
        monkeypatch.setattr("app.bundled_rules.documents", lambda: [])
    monkeypatch.setenv("ANITRICK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ANITRICK_ALLOWED_ROOTS", str(tmp_path / "media"))
    monkeypatch.setenv("ANITRICK_SCHEDULER", "false")
    (tmp_path / "media").mkdir()
    settings.cache_clear()
    attempts.clear()
    yield tmp_path
    if db.engine:
        db.engine.dispose()
    settings.cache_clear()


@pytest.fixture
def client(environment):
    with TestClient(app) as client:
        response = client.post("/api/v1/auth/setup", json={"username": "admin", "password": "a-test-password"})
        assert response.status_code == 200
        client.headers["X-Anitrick-Request"] = "1"
        yield client


@pytest.fixture
def media_fixture(client, environment):
    from app.models import Episode, ExternalIdentity, Library, MediaFile, Season, Work
    root = environment / "media"
    source = root / "downloads" / "[Group] 测试番剧 - 01 [1080p].mkv"
    source.parent.mkdir()
    source.write_bytes(b"test-video-data" * 100)
    source.with_suffix(".zh.ass").write_text("[Script Info]\nTitle: subtitles", encoding="utf-8")
    destination = root / "shows"
    destination.mkdir()
    with db.session() as session:
        library = Library(name="番剧", path=str(destination), kind="tv")
        session.add(library)
        session.flush()
        work = Work(title="测试番剧", year=2026, kind="tv", confirmed=True, library_id=library.id)
        session.add(work)
        session.flush()
        session.add(ExternalIdentity(work_id=work.id, provider="tmdb", kind="tv", external_id="123"))
        session.add(Season(work_id=work.id, number=1, title="第一季", external_ids={"tmdb": "321"}))
        session.add(Episode(work_id=work.id, season=1, number=1, title="相遇", air_date="2020-01-01", external_ids={"tmdb": "456"}))
        session.add(Episode(work_id=work.id, season=1, number=2, title="再会", air_date="2020-01-08"))
        session.add(Episode(work_id=work.id, season=1, number=3, title="未来", air_date="2099-01-01"))
        session.add(Episode(work_id=work.id, season=1, number=4, title="待定"))
        media = MediaFile(path=str(source), library_id=library.id, work_id=work.id, season=1, episode=1,
            size=source.stat().st_size, mtime=source.stat().st_mtime, state="matched")
        session.add(media)
        session.flush()
        return {"root": root, "source": source, "destination": destination, "library_id": library.id,
                "work_id": work.id, "file_id": media.id}
