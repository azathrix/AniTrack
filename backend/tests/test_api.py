from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.db import session
from app.models import Admin, DownloadTask, Downloader, Episode, Feed, Resource, Subscription
from app.resources import resource_key
from app.security import encrypt
from app.subscriptions import evaluate_resource


def test_auth_and_csrf(client):
    assert client.get("/api/v1/auth/status").json()["authenticated"]
    client.headers.pop("X-Anitrick-Request")
    assert client.post("/api/v1/system/backup").status_code == 403
    client.headers["X-Anitrick-Request"] = "1"
    assert client.post("/api/v1/auth/setup", json={"username": "other", "password": "a-test-password"}).status_code == 409
    assert client.post("/api/v1/auth/logout").status_code == 200
    assert client.get("/api/v1/works").status_code == 401
    assert client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong-password"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"username": "admin", "password": "a-test-password"}).status_code == 200


def test_library_rejects_overlap_and_escape(client, environment):
    root = environment / "media"
    sub = root / "shows"
    sub.mkdir()
    assert client.post("/api/v1/libraries", json={"name": "A", "path": str(root)}).status_code == 200
    assert client.post("/api/v1/libraries", json={"name": "B", "path": str(sub)}).status_code == 400
    assert client.get("/api/v1/paths", params={"path": str(environment)}).status_code == 400


def test_settings_encrypt_and_never_return_secrets(client):
    assert client.put("/api/v1/settings/providers", json={"tmdb_token": "test-sensitive-token"}).status_code == 200
    result = client.get("/api/v1/settings").json()
    assert "test-sensitive-token" not in str(result)
    assert "tmdb_token" in result["providers"]["configured"]
    downloader = client.post("/api/v1/downloaders", json={"name": "qB", "kind": "qbittorrent", "url": "http://nas:8081", "credentials": {"password": "secret-download"}})
    assert downloader.status_code == 200
    assert "secret-download" not in downloader.text
    assert "secret-download" not in client.get("/api/v1/downloaders").text


def test_download_dedup_and_airdate(client, media_fixture):
    d = client.post("/api/v1/downloaders", json={"name": "qB", "kind": "qbittorrent", "url": "http://nas:8081"}).json()
    body = {"downloader_id": d["id"], "uri": "magnet:?xt=urn:btih:" + "a" * 40,
            "work_id": media_fixture["work_id"], "library_id": media_fixture["library_id"], "season": 1, "episode": 2}
    first = client.post("/api/v1/downloads", json=body)
    assert first.status_code == 200 and first.json()["created"]
    second = client.post("/api/v1/downloads", json={**body, "uri": "magnet:?xt=urn:btih:" + "b" * 40})
    assert second.json()["id"] == first.json()["id"] and not second.json()["created"]
    assert client.post("/api/v1/downloads", json={**body, "episode": 3, "uri": "magnet:?xt=urn:btih:" + "c" * 40}).status_code == 400
    assert client.post("/api/v1/downloads", json={**body, "episode": 1, "uri": "magnet:?xt=urn:btih:" + "d" * 40}).status_code == 400


def test_rss_filters_are_explainable(media_fixture):
    with session() as db:
        d = Downloader(name="test", kind="qbittorrent", url="http://nas")
        db.add(d)
        db.flush()
        subscription = Subscription(work_id=media_fixture["work_id"], library_id=media_fixture["library_id"], downloader_id=d.id,
            season=1, filters={"include": "测试番剧", "resolution": "1080p"})
        db.add(subscription)
        db.flush()
        candidate = Resource(id="r1", title="测试番剧 - 02 1080p", key="test", uri="magnet:test", parsed={"episode": 2})
        assert evaluate_resource(db, subscription, candidate)["accepted"]
        candidate.parsed = {"episode": 1}
        assert evaluate_resource(db, subscription, candidate)["reason"] == "已收录"
        candidate.parsed = {"episode": 2, "episode_end": 12}
        assert "合集" in evaluate_resource(db, subscription, candidate)["reason"]


def test_magnet_hash_canonicalization():
    assert resource_key("magnet:?xt=urn:btih:" + "A" * 40 + "&dn=first") == resource_key("magnet:?dn=other&xt=urn:btih:" + "a" * 40)


def test_backup(client, environment):
    response = client.post("/api/v1/system/backup")
    assert response.status_code == 200
    assert (environment / "config" / "backups" / response.json()["name"]).exists()
