import time
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from sqlalchemy import select

from app import playback
from app.db import session, set_setting
from app.models import DownloadTask, MediaFile, Rule, Subscription
from app.resources import KazumiProvider


@pytest.fixture(autouse=True)
def playback_sessions():
    playback.sessions.clear()
    yield
    playback.sessions.clear()


def test_local_video_range_head_and_auth(client, media_fixture):
    url = f"/api/v1/playback/files/{media_fixture['file_id']}"
    response = client.get(url, headers={"Range": "bytes=2-9"})
    assert response.status_code == 206
    assert response.content == media_fixture["source"].read_bytes()[2:10]
    assert response.headers["content-range"].startswith("bytes 2-9/")
    assert client.head(url).content == b""
    assert client.get(url, headers={"Range": "bytes=999999999-"}).status_code == 416
    client.cookies.clear()
    assert client.get(url).status_code == 401


def test_local_video_cannot_read_outside_mount(client, media_fixture, environment):
    secret = environment / "secret.mp4"
    secret.write_bytes(b"private")
    with session() as db:
        db.get(MediaFile, media_fixture["file_id"]).path = str(secret)
    response = client.get(f"/api/v1/playback/files/{media_fixture['file_id']}")
    assert response.status_code == 400 and b"private" not in response.content


def test_resolve_tracks_episode_url_when_site_order_changes(client, monkeypatch):
    with session() as db:
        rule = Rule(name="fixture", document={})
        db.add(rule)
        db.flush()
        identity = rule.id
    monkeypatch.setattr(KazumiProvider, "__init__", lambda *args: None)
    monkeypatch.setattr(KazumiProvider, "chapters", AsyncMock(return_value=[{"name": "线路 1", "episodes": [
        {"url": "https://site.test/2"}, {"url": "https://site.test/1"}]}]))
    resolve = AsyncMock(return_value={"url": "https://cdn.test/1.mp4?token=secret", "type": "http"})
    monkeypatch.setattr(KazumiProvider, "resolve", resolve)
    payload = {"rule_id": identity, "source": "https://site.test/show", "road": 0, "road_name": "线路 1", "episode": 0, "episode_url": "https://site.test/1"}
    response = client.post("/api/v1/playback/resolve", json=payload)
    assert response.status_code == 200
    resolve.assert_awaited_once_with("https://site.test/1")
    assert "secret" not in response.text and "cdn.test" not in response.text
    with session() as db:
        assert db.scalar(select(DownloadTask)) is None
    assert client.post("/api/v1/playback/resolve", json={**payload, "episode_url": "https://site.test/removed"}).status_code == 400
    result = response.json()
    assert client.post(f"/api/v1/playback/sessions/{result['session_id']}/close").status_code == 200
    assert client.get(result["url"]).status_code == 410


def test_proxy_range_preserves_required_headers_and_closes_client(client):
    result = playback.new_session({"url": "https://cdn.test/a.mp4", "headers": {"Referer": "https://site.test/play", "Range": "bytes=0-"}})
    with respx.mock() as mock:
        route = mock.get("https://cdn.test/a.mp4").respond(206, stream=httpx.ByteStream(b"abcdef"), headers={"content-type": "video/mp4", "content-range": "bytes 6-11/20", "content-length": "6"})
        response = client.get(result["url"], headers={"Range": "bytes=6-11"})
        assert response.status_code == 206 and response.content == b"abcdef"
        assert response.headers["content-range"] == "bytes 6-11/20"
        request = route.calls.last.request
        assert request.headers["range"] == "bytes=6-11" and request.headers["referer"] == "https://site.test/play"
        assert "anitrick_session" not in request.headers.get("cookie", "")


def test_hls_rewrites_nested_manifests_keys_and_segments(client):
    result = playback.new_session({"url": "https://cdn.test/show/master.m3u8", "type": "hls", "headers": {"Referer": "https://site.test/play"}})
    with respx.mock() as mock:
        mock.get("https://cdn.test/show/master.m3u8").respond(200, text='#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=300000\n480/index.m3u8\n')
        response = client.get(result["url"])
        child = response.text.splitlines()[-1]
        assert child.startswith("/api/v1/playback/streams/") and "cdn.test" not in response.text
        mock.get("https://cdn.test/show/480/index.m3u8").respond(200, text='#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="../key"\n#EXTINF:4,\npart.ts\n#EXT-X-ENDLIST')
        child_response = client.get(child)
        key_url = child_response.text.split('URI="')[1].split('"')[0]
        segment = child_response.text.splitlines()[-2]
        mock.get("https://cdn.test/show/key").respond(200, stream=httpx.ByteStream(b"0123456789abcdef"))
        mock.get("https://cdn.test/show/480/part.ts").respond(200, stream=httpx.ByteStream(b"segment"))
        assert client.get(key_url).content == b"0123456789abcdef"
        assert client.get(segment).content == b"segment"
        assert client.get(child).text == child_response.text  # Stable opaque handles.


def test_proxy_handles_expiry_html_and_unknown_handles(client):
    result = playback.new_session({"url": "https://cdn.test/a.mp4"})
    with respx.mock() as mock:
        mock.get("https://cdn.test/a.mp4").respond(200, text="<html>blocked</html>", headers={"content-type": "text/html"})
        assert client.get(result["url"]).status_code == 502
    assert client.get(result["url"] + "other").status_code == 410
    playback.sessions[result["session_id"]]["expires"] = time.monotonic() - 1
    assert client.get(result["url"]).status_code == 410


@pytest.mark.parametrize("completed", [False, True])
def test_cancel_follow_preserves_history_even_when_configuration_is_broken(client, media_fixture, completed):
    with session() as db:
        subscription = Subscription(kind="kazumi", work_id=media_fixture["work_id"], library_id=media_fixture["library_id"],
            binding={"rule_id": "deleted-source"}, enabled=not completed, baseline=12,
            last_checked="2026-01-01T00:00:00+00:00", next_check="2099-01-01T00:00:00+00:00")
        db.add(subscription)
        db.flush()
        identity = subscription.id
        set_setting(db, "subscription_completed:" + identity, {"completed": completed})
    for _ in range(2):
        assert client.post(f"/api/v1/subscriptions/{identity}/cancel").status_code == 200
    with session() as db:
        row = db.get(Subscription, identity)
        assert not row.enabled and row.next_check is None and row.baseline == 12
        assert db.get(MediaFile, media_fixture["file_id"])
    assert media_fixture["source"].exists()
    result = next(item for item in client.get("/api/v1/subscriptions").json() if item["id"] == identity)
    assert result["cancelled"] and result["completed"] == completed and result["next_check"] is None


def test_resume_follow_sets_new_daily_schedule_and_does_not_backfill(client, media_fixture, monkeypatch):
    from test_discovery_workflows import chapters, website_fixture
    data = website_fixture(media_fixture)
    body = {"kind": "kazumi", "work_id": data["work_id"], "library_id": data["library_id"], "season": 1,
        "schedule_kind": "daily", "timezone": "Asia/Hong_Kong",
        "binding": {key: value for key, value in data.items() if key not in {"work_id", "library_id", "season"}}}
    snapshot = AsyncMock(return_value=chapters(1, 2))
    monkeypatch.setattr(KazumiProvider, "chapters", snapshot)
    first = client.post("/api/v1/subscriptions", json=body).json()
    assert client.post(f"/api/v1/subscriptions/{first['id']}/cancel").status_code == 200
    snapshot.return_value = chapters(1, 2, 3)
    response = client.put(f"/api/v1/subscriptions/{first['id']}", json={**body, "binding": first["binding"], "enabled": True})
    assert response.status_code == 200
    assert response.json()["baseline"] == 3 and response.json()["next_check"].endswith("T16:00:00+00:00")
    result = next(item for item in client.get("/api/v1/subscriptions").json() if item["id"] == first["id"])
    assert result["enabled"] and not result["cancelled"] and not result["completed"]
    assert client.get("/api/v1/downloads").json() == []


def test_vod_prefetch_cache_and_close(client):
    result = playback.new_session({"url": "https://cdn.test/v.m3u8", "type": "hls"})
    identity = result["session_id"]
    with respx.mock() as mock:
        mock.get("https://cdn.test/v.m3u8").respond(200, text="#EXTM3U\n#EXTINF:4,\na.ts\n#EXTINF:4,\nb.ts\n#EXT-X-ENDLIST")
        a = mock.get("https://cdn.test/a.ts").respond(200, stream=httpx.ByteStream(b"one"))
        b = mock.get("https://cdn.test/b.ts").respond(200, stream=httpx.ByteStream(b"two"))
        first, second = [x for x in client.get(result["url"]).text.splitlines() if x.startswith("/")]
        assert client.get(first).content == b"one"
        assert client.get(first).content == b"one" and b.called
        assert client.get(second).content == b"two"
        assert a.call_count == b.call_count == 1
        http = playback.sessions[identity]["http"]
        assert client.post(f"/api/v1/playback/sessions/{identity}/close").is_success
        assert http.is_closed and not any(key[0] == identity for key in playback._cache)
