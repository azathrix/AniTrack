import gzip

import httpx
import pytest

from app.db import session
from app.models import Downloader, DownloadTask, Feed
from app.network import bounded_request
from app.resources import KazumiProvider, refresh_feed, resolve_media
from app.transfers import dispatch_download


class LargeBody(httpx.AsyncByteStream):
    def __init__(self):
        self.read = 0
        self.closed = False

    async def __aiter__(self):
        for _ in range(192):  # 12 MiB, without Content-Length
            self.read += 65536
            yield b"x" * 65536

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize("entry", ["rule", "page", "feed", "torrent"])
async def test_oversized_responses_stop_reading_at_limit(client, monkeypatch, entry):
    body = LargeBody()
    transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=body))
    def make_client():
        return httpx.AsyncClient(transport=transport)
    monkeypatch.setattr("app.resources.client", make_client)
    monkeypatch.setattr("app.network.client", make_client)
    url = "https://fixture.test/large"
    with pytest.raises(ValueError, match="8 MB"):
        if entry == "page":
            await resolve_media(url)
        elif entry == "rule":
            provider = KazumiProvider({"name": "fixture", "baseURL": "https://fixture.test",
                "searchURL": "/search", "searchList": "//a", "searchName": ".", "searchResult": ".",
                "chapterRoads": "//div", "chapterResult": "//a"})
            await provider.request({"url": url}, {})
        elif entry == "feed":
            with session() as db:
                feed = Feed(name="fixture", url=url)
                db.add(feed)
                db.flush()
            await refresh_feed(feed.id)
        else:
            with session() as db:
                downloader = Downloader(name="fixture", kind="qbittorrent", url="http://fixture.test")
                db.add(downloader)
                db.flush()
                task = DownloadTask(downloader_id=downloader.id, title="fixture", uri=url, resource_key="large")
                db.add(task)
                db.flush()
            await dispatch_download(task.id, lambda *_: None)
    assert body.read <= 8 * 1024 * 1024 + 65536
    assert body.closed


async def test_declared_oversize_is_rejected_before_body():
    body = LargeBody()
    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers={"Content-Length": str(12 * 1024 * 1024)}, stream=body))) as http:
        with pytest.raises(ValueError, match="8 MB"):
            await bounded_request(http, "GET", "https://fixture.test")
    assert body.read == 0 and body.closed


async def test_redirect_charset_and_decoded_limit():
    async def serve(request):
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "/text"})
        data = ("正确响应" if request.url.path == "/text" else "x" * 200000).encode("gb18030")
        return httpx.Response(200, headers={"Content-Type": "text/plain; charset=gb18030",
            "Content-Encoding": "gzip"}, content=gzip.compress(data))
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), follow_redirects=True) as http:
        response = await bounded_request(http, "GET", "https://fixture.test/redirect")
        assert response.text == "正确响应"
        assert str(response.url) == "https://fixture.test/text"
        with pytest.raises(ValueError):
            await bounded_request(http, "GET", "https://fixture.test/large", limit=100000)
