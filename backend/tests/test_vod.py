from urllib.parse import parse_qs

import httpx
import pytest
import respx
from sqlalchemy import select

from app.db import session
from app.models import Rule
from app.resources import resource_provider
from app.search import run_search

API = "https://vod.test/api.php/provide/vod/"
DOCUMENT = {"name": "影视测试", "provider": "maccms", "baseURL": API + "?key=fixed"}


@respx.mock
async def test_search_pages_and_multiline_detail(client):
    calls = []

    def response(request):
        q = parse_qs(request.url.query.decode())
        calls.append(q)
        assert q["key"] == ["fixed"]
        if "ids" in q:
            return httpx.Response(200, json={"list": [{"vod_id": 8, "vod_play_from": "主线$$$备用",
                "vod_play_url": "第02集$https://media.test/2.m3u8?token=x$y#第01集$https://media.test/1.mp4#重复$https://media.test/1.mp4#坏地址$javascript:evil$$$正片$https://media.test/other.m3u8"}]})
        page = q["pg"][0]
        assert q["wd"] == ["中文 & 名称"]
        return httpx.Response(200, json={"code": 1, "pagecount": 2, "list": [
            {"vod_id": 8 if page == "1" else 9, "vod_name": "剧集" if page == "1" else "电影", "vod_pic": "/poster.jpg", "type_name": "欧美剧" if page == "1" else "科幻片"}]})

    respx.get("https://vod.test/api.php/provide/vod").mock(side_effect=response)
    provider = resource_provider(DOCUMENT)
    results = await provider.search("中文 & 名称")
    assert [r["kind"] for r in results] == ["tv", "movie"]
    assert results[0]["poster"] == "https://vod.test/poster.jpg"
    roads = await provider.chapters(results[0]["source"])
    assert [r["name"] for r in roads] == ["主线", "备用"]
    assert len(roads[0]["episodes"]) == 2
    assert [e["parsed"]["episode"] for e in roads[0]["episodes"]] == [2, 1]
    assert roads[0]["episodes"][0]["url"].endswith("token=x$y")
    with pytest.raises(ValueError, match="不属于"):
        await provider.chapters("https://other.test/api?ids=8")
    with pytest.raises(ValueError, match="有效 ID"):
        await provider.chapters(API + "?ids=8,9")
    assert len(calls) == 3


@pytest.mark.parametrize("body,expected", [({"list": None}, []), ({"code": 0, "list": []}, "有效"), ({"list": {}}, "格式"), ({"oops": []}, "有效")])
@respx.mock
async def test_empty_and_broken_api_responses(client, body, expected):
    respx.get("https://vod.test/api.php/provide/vod").mock(return_value=httpx.Response(200, json=body))
    provider = resource_provider(DOCUMENT)
    if isinstance(expected, str):
        with pytest.raises(ValueError, match=expected):
            await provider.search("x")
    else:
        assert await provider.search("x") == expected


def test_import_source_lists_is_idempotent_and_does_not_execute_spiders(client):
    data = {"sources": [{"name": "影视", "url": API}, {"name": "同地址", "url": API.rstrip("/")}, {"name": "错误", "url": "file:///secrets"}]}
    first = client.post("/api/v1/rules/sources/import", json={"document": data}).json()
    assert first["installed"] == ["影视"] and len(first["skipped"]) == 2
    second = client.post("/api/v1/rules/sources/import", json={"document": data}).json()
    assert second["existing"] == ["影视"] and not second["installed"]
    tvbox = {"sites": [{"name": "spider", "type": 3, "api": "https://evil.test/script.js"},
        {"name": "关", "type": 1, "searchable": 0, "api": API},
        {"name": "XML", "type": 1, "api": API + "at/xml/"},
        {"name": "第二个", "type": 1, "api": "https://second.test/api"}]}
    result = client.post("/api/v1/rules/sources/import", json={"document": tvbox}).json()
    assert result["installed"] == ["第二个"] and len(result["skipped"]) == 3
    assert client.post("/api/v1/rules/sources/import", json={"document": {"spider": "x"}}).status_code == 400


@respx.mock
async def test_direct_media_line_precedes_embedded_player(client):
    respx.get("https://vod.test/api.php/provide/vod").mock(return_value=httpx.Response(200, json={"list": [{
        "vod_id": 1, "vod_play_from": "网页$$$HLS", "vod_play_url": "第01集$https://site.test/player?id=1$$$第01集$https://media.test/1.m3u8"}]}))
    roads = await resource_provider(DOCUMENT).chapters(API + "?ids=1")
    assert [road["name"] for road in roads] == ["HLS", "网页"]


@respx.mock
def test_rotating_media_url_keeps_episode_identity_and_resolves_fresh_url(client):
    rule = client.post("/api/v1/rules", json={"document": DOCUMENT}).json()
    source = API + "?ids=1"
    endpoint = respx.get("https://vod.test/api.php/provide/vod")
    def body(token):
        return {"list": [{"vod_id": 1, "vod_play_from": "HLS", "vod_play_url": f"第01集$https://media.test/1.m3u8?t={token}#第02集$https://media.test/2.m3u8?t={token}"}]}
    endpoint.mock(return_value=httpx.Response(200, json=body("old")))
    old = client.get(f'/api/v1/rules/{rule["id"]}/chapters', params={"source": source}).json()[0]["episodes"][1]
    endpoint.mock(return_value=httpx.Response(200, json=body("new")))
    fresh = client.get(f'/api/v1/rules/{rule["id"]}/chapters', params={"source": source}).json()[0]["episodes"][1]
    assert old["id"] == fresh["id"] and old["url"] != fresh["url"]
    playback = client.post("/api/v1/playback/resolve", json={"rule_id": rule["id"], "source": source,
        "road": 0, "episode": 1, "episode_url": old["url"], "episode_id": old["id"]})
    assert playback.status_code == 200
    media = respx.get("https://media.test/2.m3u8?t=new").mock(return_value=httpx.Response(200, text="#EXTM3U\n"))
    assert client.get(playback.json()["url"]).status_code == 200
    assert media.called


@respx.mock
async def test_aggregate_search_scope_and_playback_headers(client):
    document = {**DOCUMENT, "referer": "https://vod.test/watch", "headers": {"X-Media": "test"}}
    rule = client.post("/api/v1/rules", json={"document": document}).json()
    respx.get("https://vod.test/api.php/provide/vod").mock(return_value=httpx.Response(200, json={"list": [{
        "vod_id": 1, "vod_name": "电影", "vod_play_from": "高清", "vod_play_url": "正片$https://media.test/1.m3u8"}]}))
    created = client.post("/api/v1/resources/search", json={"q": "电影", "scope": "vod"}).json()
    result = await run_search(created["id"])
    assert len(result["groups"]) == 1 and result["groups"][0]["kind"] == "maccms"
    source = result["groups"][0]["items"][0]["source"]
    respx.get("https://media.test/1.m3u8").mock(return_value=httpx.Response(200, text="#EXTM3U\n#EXTINF:4,\nfirst.ts\n", headers={"Content-Type": "application/vnd.apple.mpegurl"}))
    segment = respx.get("https://media.test/first.ts").mock(return_value=httpx.Response(200, content=b"segment"))
    playback = client.post("/api/v1/playback/resolve", json={"rule_id": rule["id"], "source": source, "road": 0, "episode": 0}).json()
    playlist = client.get(playback["url"])
    assert playlist.status_code == 200 and playback["type"] == "m3u8"
    proxied = playlist.text.strip().splitlines()[-1]
    assert client.get(proxied).content == b"segment"
    assert segment.calls.last.request.headers["Referer"] == "https://vod.test/watch"
    assert segment.calls.last.request.headers["X-Media"] == "test"
    assert client.post("/api/v1/resources/search", json={"q": "x", "scope": "bad"}).status_code == 400


@respx.mock
def test_source_test_does_not_install_and_disabled_source_cannot_play(client):
    respx.get("https://vod.test/api.php/provide/vod").mock(return_value=httpx.Response(200, json={"list": []}))
    assert client.post("/api/v1/rules/sources/test", json={"document": DOCUMENT}).json() == {"count": 0}
    with session() as db:
        assert not db.scalar(select(Rule))
    rule = client.post("/api/v1/rules", json={"document": DOCUMENT}).json()
    client.put(f'/api/v1/rules/{rule["id"]}', json={"enabled": False})
    response = client.get(f'/api/v1/rules/{rule["id"]}/chapters', params={"source": API + "?ids=1"})
    assert response.status_code == 400
    bad = client.post("/api/v1/rules", json={"document": {**DOCUMENT, "headers": {"X-Bad": "a\r\nb"}}})
    assert bad.status_code == 400


@respx.mock
def test_cinema_browse_without_keyword_paginates_and_isolates_sources(client):
    from app.db import set_setting
    from app.models import Work
    rule = client.post("/api/v1/rules", json={"document": DOCUMENT}).json()
    client.post("/api/v1/rules", json={"document": {**DOCUMENT, "name": "故障", "baseURL": "https://failed.test/api"}})
    disabled = client.post("/api/v1/rules", json={"document": {**DOCUMENT, "name": "停用", "baseURL": "https://disabled.test/api"}}).json()
    client.put(f'/api/v1/rules/{disabled["id"]}', json={"enabled": False})
    with session() as db:
        work = Work(title="已录入电影", kind="movie", confirmed=True)
        db.add(work)
        db.flush()
        identity = work.id
        set_setting(db, "website_bindings:" + identity, {"1": {"rule_id": rule["id"], "source": API + "?ids=1"}})
    calls = []
    def listing(request):
        calls.append(dict(request.url.params))
        return httpx.Response(200, json={"pagecount": 2, "list": [
            {"vod_id": 1, "vod_name": "电影", "type_name": "科幻片", "vod_pic": "/poster.jpg", "vod_year": "2026", "vod_douban_score": "8.8"},
            {"vod_id": 2, "vod_name": "剧集", "type_name": "欧美剧", "vod_douban_score": "unknown"},
            {"vod_id": 3, "vod_name": "综艺", "type_name": "综艺"}]})
    respx.get("https://vod.test/api.php/provide/vod").mock(side_effect=listing)
    respx.get("https://failed.test/api").mock(return_value=httpx.Response(503))
    result = client.get("/api/v1/discover/cinema").json()
    assert [i["title"] for i in result["items"]] == ["电影", "剧集"]
    assert result["items"][0]["work_id"] == identity
    assert result["items"][0]["rating"] == 8.8
    assert result["items"][0]["poster"] == "https://vod.test/poster.jpg"
    assert result["items"][1]["rating"] == 0
    assert result["has_more"] and len(result["errors"]) == 1
    assert not client.get("/api/v1/discover/cinema?page=2").json()["has_more"]
    assert all("wd" not in call for call in calls)
    assert [c["pg"] for c in calls] == ["1", "2"]
    assert client.get("/api/v1/discover/cinema?page=0").status_code == 422


def test_cinema_without_sources_is_empty(client):
    assert client.get("/api/v1/discover/cinema").json() == {"items": [], "has_more": False, "errors": [], "catalog": "sources"}


@respx.mock
def test_cinema_popular_keeps_movie_and_tv_identity_separate(client):
    from app.db import set_setting
    from app.models import ExternalIdentity, Work
    with session() as db:
        set_setting(db, "providers", {"tmdb_token": "fixture-token"})
        work = Work(title="电影", kind="movie", confirmed=True)
        db.add(work)
        db.flush()
        identity = work.id
        db.add(ExternalIdentity(work_id=identity, provider="tmdb", external_id="42", kind="movie"))
    responses = {kind: respx.get(f"https://api.themoviedb.org/3/{kind}/popular").mock(return_value=httpx.Response(200, json={
        "total_pages": 3, "results": [{"id": 42, "title": kind, "vote_average": 8.5}]})) for kind in ["movie", "tv"]}
    result = client.get("/api/v1/discover/cinema").json()
    assert result["catalog"] == "tmdb" and result["has_more"]
    assert result["items"][0]["work_id"] == identity
    assert result["items"][1]["work_id"] is None
    movies = client.get("/api/v1/discover/cinema?kind=movie&page=3&catalog=tmdb").json()
    assert len(movies["items"]) == 1 and not movies["has_more"]
    assert responses["movie"].calls.last.request.url.params["page"] == "3"
    assert responses["movie"].calls.last.request.url.params["language"] == "zh-CN"
    # A failing later page never switches into a different catalogue.
    responses["movie"].mock(return_value=httpx.Response(503))
    assert client.get("/api/v1/discover/cinema?kind=movie&page=2&catalog=tmdb").status_code == 400
    fallback = client.get("/api/v1/discover/cinema?kind=movie&page=2").json()
    assert fallback["catalog"] == "sources" and fallback["errors"][0]["name"] == "TMDB"
