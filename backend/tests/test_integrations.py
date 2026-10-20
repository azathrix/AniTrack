import base64
import json
from urllib.parse import quote

import httpx
import pytest
import respx
from sqlalchemy import select

from app.db import session
from app.downloaders import adapter
from app.models import Downloader, Feed, Resource
from app.resources import KazumiProvider, player_media_url, refresh_feed, resolve_media, validate_rule
from app.security import encrypt


def make_downloader(kind):
    return Downloader(name="test", kind=kind, url="http://nas.test:8080", credentials=encrypt({"username": "u", "password": "p", "token": "rpc-key"}), options={})


@respx.mock
async def test_qbittorrent_v5_login_normalize_remove(client):
    base = "http://nas.test:8080/api/v2"
    respx.post(base + "/auth/login").mock(return_value=httpx.Response(200, text="Ok.", headers={"Set-Cookie": "SID=test"}))
    respx.get(base + "/app/version").mock(return_value=httpx.Response(200, text="v5.0.0"))
    respx.get(base + "/torrents/info").mock(return_value=httpx.Response(200, json=[{"hash": "abc", "name": "Test", "state": "uploading", "progress": 1, "save_path": "/downloads", "size": 100}]))
    stop = respx.post(base + "/torrents/stop").mock(return_value=httpx.Response(200))
    delete = respx.post(base + "/torrents/delete").mock(return_value=httpx.Response(200))
    async with adapter(make_downloader("qbittorrent")) as remote:
        result = await remote.tasks()
        assert result[0]["complete"] and result[0]["state"] == "completed"
        await remote.action("abc", "pause")
        await remote.action("abc", "remove")
    assert stop.called
    assert b"deleteFiles=false" in delete.calls[0].request.content


@respx.mock
async def test_qbittorrent_bad_login_is_rejected(client):
    respx.post("http://nas.test:8080/api/v2/auth/login").mock(return_value=httpx.Response(200, text="Fails."))
    with pytest.raises(ValueError, match="登录失败"):
        async with adapter(make_downloader("qbittorrent")):
            pass


@respx.mock
async def test_transmission_session_negotiation_and_duplicate(client):
    import json
    count = 0
    def handler(request):
        nonlocal count
        count += 1
        if count == 1:
            return httpx.Response(409, headers={"X-Transmission-Session-Id": "session-key"})
        assert request.headers["X-Transmission-Session-Id"] == "session-key"
        data = json.loads(request.content)
        if data["method"] == "session-get":
            return httpx.Response(200, json={"result": "success", "arguments": {"rpc-version": 17}})
        if data["method"] == "torrent-add":
            return httpx.Response(200, json={"result": "success", "arguments": {"torrent-duplicate": {"hashString": "existing"}}})
        return httpx.Response(200, json={"result": "success", "arguments": {}})
    respx.post("http://nas.test:8080/transmission/rpc").mock(side_effect=handler)
    async with adapter(make_downloader("transmission")) as remote:
        with pytest.raises(ValueError, match="明确接管"):
            await remote.add("magnet:test", {"task_id": "abc"})


@respx.mock
async def test_transmission_modern_protocol(client):
    import json
    def handler(request):
        data = json.loads(request.content)
        if data["method"] == "session-get":
            return httpx.Response(200, json={"error": {"code": -32601, "message": "unsupported"}})
        assert data["jsonrpc"] == "2.0"
        if data["method"] == "session_get":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"rpc_version": 18}})
        if data["method"] == "torrent_get":
            return httpx.Response(200, json={"result": {"torrents": [{"hash_string": "hash", "name": "Modern", "percent_done": 1, "status": 6, "rate_download": 0, "download_dir": "/downloads", "total_size": 100}]}})
        return httpx.Response(200, json={"result": {}})
    respx.post("http://nas.test:8080/transmission/rpc").mock(side_effect=handler)
    async with adapter(make_downloader("transmission")) as remote:
        tasks = await remote.tasks()
    assert tasks[0]["id"] == "hash" and tasks[0]["complete"]


@respx.mock
async def test_aria2_secret_and_followed_magnet(client):
    import json
    def handler(request):
        data = json.loads(request.content)
        assert data["params"][0] == "token:rpc-key"
        if data["method"] == "aria2.tellActive":
            result = [{"gid": "child", "following": "parent", "status": "active", "dir": "/downloads", "totalLength": "200", "completedLength": "100", "downloadSpeed": "50", "files": [{"path": "/downloads/video.mkv"}]}]
        elif data["method"] == "aria2.tellStopped":
            result = [{"gid": "parent", "followedBy": ["child"], "status": "complete"}]
        else:
            result = []
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": "anitrick", "result": result})
    respx.post("http://nas.test:8080/jsonrpc").mock(side_effect=handler)
    async with adapter(make_downloader("aria2")) as remote:
        tasks = await remote.tasks()
    assert len(tasks) == 1 and tasks[0]["following"] == "parent" and tasks[0]["progress"] == 0.5


@respx.mock
async def test_rss_repeat_refresh_deduplicates(client):
    document = '<rss version="2.0"><channel><title>Feed</title><item><title>Show S01E02 1080p</title><guid>1</guid><enclosure url="https://source.test/show.torrent" type="application/x-bittorrent"/></item></channel></rss>'
    respx.get("https://source.test/rss").mock(return_value=httpx.Response(200, text=document))
    with session() as db:
        feed = Feed(name="Test", url="https://source.test/rss")
        db.add(feed)
        db.flush()
        identity = feed.id
    assert (await refresh_feed(identity))["added"] == 1
    assert (await refresh_feed(identity))["added"] == 0
    with session() as db:
        rows = list(db.scalars(select(Resource)))
        assert len(rows) == 1 and rows[0].parsed["episode"] == 2


@respx.mock
async def test_kazumi_xpath_relative_selectors(client):
    rule = {"name": "fixture", "baseURL": "https://source.test", "searchURL": "https://source.test/search?q=@keyword", "searchList": "//article", "searchName": "//a", "searchResult": "//a", "chapterRoads": "//section", "chapterResult": "//a"}
    respx.get("https://source.test/search").mock(return_value=httpx.Response(200, text='<main><article><a href="/a">作品 A</a></article><article><a href="/b">作品 B</a></article></main>'))
    respx.get("https://source.test/a").mock(return_value=httpx.Response(200, text='<section><a href="/play/1">第12集</a><a href="/preview">预告</a></section><section><a href="/play/2">第2集</a></section>'))
    provider = KazumiProvider(rule)
    rows = await provider.search("作品")
    assert [r["title"] for r in rows] == ["作品 A", "作品 B"]
    roads = await provider.chapters(rows[0]["source"])
    assert roads[0]["episodes"][0]["url"] == "https://source.test/play/1"
    assert roads[0]["episodes"][0]["parsed"]["episode"] == 12
    assert roads[0]["episodes"][1]["parsed"].get("episode") is None
    assert len(roads) == 2


@respx.mock
async def test_kazumi_lazy_covers_prefer_actual_image_over_placeholder(client):
    rule = {"name": "covers", "baseURL": "https://source.test", "searchURL": "/search?q=@keyword",
        "searchList": "//article", "searchName": "//a", "searchResult": "//a", "chapterRoads": "//section", "chapterResult": "//a"}
    respx.get("https://source.test/search").mock(return_value=httpx.Response(200, text='''<main>
        <article><a href="/1">A</a><img src="/placeholder.jpg" data-original="/cover-a.jpg"></article>
        <article><a href="/2">B</a><img src="/placeholder.jpg" data-src="/cover-b.jpg"></article>
        <article><a href="/3">C</a><img src="/cover-c.jpg"></article>
        </main>'''))
    rows = await KazumiProvider(rule).search("test")
    assert [r["poster"] for r in rows] == [f"https://source.test/cover-{n}.jpg" for n in "abc"]


@respx.mock
async def test_kazumi_json_variables_and_indices(client):
    rule = {"name": "api fixture", "baseURL": "https://source.test", "searchMode": "api", "chapterMode": "api",
        "searchApiConfig": {"request": {"url": "/search", "query": {"q": "@keyword"}}, "listPath": "$.items[*]", "namePath": "$.name", "sourcePath": "$.id"},
        "chapterApiConfig": {"request": {"url": "/detail/@source"}, "format": "nested", "roadsPath": "$.roads[*]", "roadNamePath": "$.name", "episodesPath": "$.episodes[*]", "episodeNamePath": "$.name", "episodeUrlPath": "", "variables": {"slug": "$.slug"}, "episodePage": {"url": "/play/@slug", "query": {"r": "@roadIndex", "e": "@episodeIndex"}}}}
    respx.get("https://source.test/search").mock(return_value=httpx.Response(200, json={"items": [{"name": "作品", "id": "abc"}]}))
    respx.get("https://source.test/detail/abc").mock(return_value=httpx.Response(200, json={"slug": "xyz", "roads": [{"name": "线路", "episodes": [{"name": "第1集"}, {"name": "第2集"}]}]}))
    provider = KazumiProvider(rule)
    assert (await provider.search("作品"))[0]["source"] == "abc"
    roads = await provider.chapters("abc")
    assert roads[0]["episodes"][1]["url"] == "https://source.test/play/xyz?r=0&e=1"
    assert roads[0]["episodes"][1]["parsed"]["episode"] == 2


@respx.mock
async def test_resolve_hls_and_missing_browser(client):
    respx.get("https://source.test/play").mock(return_value=httpx.Response(200, text='<script>var url="https:\\/\\/video.test\\/a.m3u8?key=abc"</script>'))
    result = await resolve_media("https://source.test/play")
    assert result["type"] == "hls" and result["headers"]["Referer"] == "https://source.test/play"
    respx.get("https://source.test/complex").mock(return_value=httpx.Response(200, text='<html><body>javascript</body></html>'))
    with pytest.raises(ValueError, match="网页解析"):
        await resolve_media("https://source.test/complex")
    respx.get("https://source.test/advert").mock(return_value=httpx.Response(200, text='''<script>
        var PlayConfig = {'Url': encrypted, 'Kpadmp4': 'https://video.test/adposter.mp4'};
        </script>'''))
    with pytest.raises(ValueError, match="网页解析"):
        await resolve_media("https://source.test/advert")


def test_unsupported_rule_is_not_silently_imported():
    with pytest.raises(ValueError, match="模式"):
        validate_rule({"name": "bad", "baseURL": "https://source.test", "searchMode": "javascript"})


@pytest.mark.parametrize("encoding", [0, 1, 2, "2"])
@respx.mock
async def test_encoded_player_url_uses_selected_media_without_browser(client, encoding):
    url = "https://cdn.test/%E7%AC%AC24%E9%9B%86.mp4?key=a%2Fb"
    encoded = quote(url, safe="") if str(encoding) in {"1", "2"} else url
    if str(encoding) == "2":
        encoded = base64.b64encode(encoded.encode()).decode()
    body = "var player_aaaa=" + json.dumps({"flag": "play", "encrypt": encoding, "url": encoded,
        "url_next": "https://cdn.test/next.mp4"}) + "; var ad='https://cdn.test/ad.mp4';"
    respx.get("https://source.test/play").respond(200, text=body)
    result = await resolve_media("https://source.test/play", {"User-Agent": "fixture"})
    assert result == {"url": url, "type": "http", "headers": {"User-Agent": "fixture", "Referer": "https://source.test/play"}}


@pytest.mark.parametrize("player", [
    {"flag": "play", "encrypt": 2, "url": "not base64!"},
    {"flag": "play", "encrypt": 9, "url": "https://cdn.test/a.mp4"},
    {"flag": "advert", "encrypt": 0, "url": "https://cdn.test/ad.mp4"},
    {"flag": "play", "encrypt": 0, "url": "file:///etc/passwd.mp4"},
    {"flag": "play", "encrypt": 0, "url_next": "https://cdn.test/next.mp4"},
    {"flag": "play", "encrypt": 0, "url": "https://cdn.test/player"},
])
def test_player_config_never_evaluates_js_or_uses_next_episode(player):
    assert player_media_url("var player_aaaa=" + json.dumps(player)) is None
    assert player_media_url("var player_aaaa={url: getSecret()}") is None


@pytest.mark.parametrize("status, payload, expected", [
    (422, {"detail": "未找到可下载的媒体地址；来源可能需要交互或已失效"}, "未找到可下载"),
    (422, {"detail": [{"loc": ["body", "headers"], "input": "private-cookie"}]}, "解析接口不兼容"),
    (401, {"detail": "credentials"}, "共享密钥"),
    (503, {"detail": "请配置至少 32 位 RESOLVER_TOKEN"}, "RESOLVER_TOKEN"),
    (502, {}, "HTTP 502"),
    (200, {}, "有效的媒体地址"),
])
@respx.mock
async def test_browser_resolver_errors_are_actionable_without_validation_secrets(client, monkeypatch, status, payload, expected):
    from app.config import settings
    monkeypatch.setenv("ANITRICK_RESOLVER_URL", "http://resolver:8090")
    settings.cache_clear()
    respx.get("https://source.test/play").respond(200, text="<html>javascript player</html>")
    respx.post("http://resolver:8090/resolve").respond(status, json=payload)
    with pytest.raises(ValueError, match=expected) as result:
        await resolve_media("https://source.test/play")
    assert "private-cookie" not in str(result.value)
    assert "developer.mozilla.org" not in str(result.value)


@pytest.mark.parametrize("error, expected", [
    (httpx.ReadTimeout("resolver timed out"), "网页解析超时"),
    (httpx.ConnectError("resolver is offline"), "无法连接网页解析服务"),
])
@respx.mock
async def test_browser_resolver_connection_errors(client, monkeypatch, error, expected):
    from app.config import settings
    monkeypatch.setenv("ANITRICK_RESOLVER_URL", "http://resolver:8090")
    settings.cache_clear()
    respx.get("https://source.test/play").respond(200, text="<html>javascript player</html>")
    respx.post("http://resolver:8090/resolve").mock(side_effect=error)
    with pytest.raises(ValueError, match=expected):
        await resolve_media("https://source.test/play")
