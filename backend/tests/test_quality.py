import json
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from sqlalchemy import select

from app import quality
from app.db import session
from app.models import DownloadTask, Job, Rule


@pytest.mark.parametrize("hls,content_type,expected", [(False, "video/mp4", 123456), (True, "application/vnd.apple.mpegurl", None), (False, "text/html", None)])
async def test_quality_reports_dimensions_without_treating_manifest_as_video_size(client, monkeypatch, hls, content_type, expected):
    process = AsyncMock()
    process.returncode = 0
    process.communicate.return_value = (json.dumps({"streams": [{"width": 640, "height": 480, "codec_name": "h264"}],
        "format": {"format_name": "hls" if hls else "mov,mp4"}}).encode(), b"")
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(quality.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(quality.shutil, "which", lambda _: "ffprobe")
    url = "https://media.test/video.m3u8" if hls else "https://media.test/video.mp4"
    with respx.mock(assert_all_called=False) as mock:
        head = mock.head(url).mock(return_value=httpx.Response(200, headers={"Content-Length": "123456", "Content-Type": content_type}))
        result = await quality.inspect_media({"url": url, "type": "hls" if hls else "http", "headers": {"Referer": "https://site.test"}})
        assert head.called is not hls
    assert result == {"videos": [{"width": 640, "height": 480, "codec_name": "h264"}], "size": expected}
    args = spawn.call_args.args
    assert "Referer: https://site.test\r\n" in args
    assert "%+#1" in args and "file" not in args[args.index("-protocol_whitelist") + 1]


async def test_quality_timeout_kills_probe(client, monkeypatch):
    process = AsyncMock()
    process.returncode = None
    process.communicate.side_effect = TimeoutError
    from unittest.mock import Mock
    process.kill = Mock()
    monkeypatch.setattr(quality.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    monkeypatch.setattr(quality.shutil, "which", lambda _: "ffprobe")
    result = await quality.inspect_media({"url": "https://media.test/video.m3u8", "type": "hls"})
    assert result["warning"] and result["size"] is None
    process.kill.assert_called_once()
    process.wait.assert_awaited_once()


def test_quality_only_uses_preview_entry_and_creates_no_download(client, monkeypatch):
    from app.resources import KazumiProvider
    with session() as db:
        rule = Rule(name="test", document={})
        db.add(rule)
        db.flush()
        preview = Job(kind="completion_preview", state="completed", payload={"rule_id": rule.id},
            result={"entries": [{"id": "0", "url": "https://site.test/episode"}]})
        db.add(preview)
        db.flush()
        identity = preview.id
    resolve = AsyncMock(return_value={"url": "https://media.test/video.m3u8"})
    monkeypatch.setattr(KazumiProvider, "__init__", lambda *args: None)
    monkeypatch.setattr(KazumiProvider, "resolve", resolve)
    monkeypatch.setattr(quality, "inspect_media", AsyncMock(return_value={"videos": [{"width": 854, "height": 480}], "size": None}))
    response = client.post("/api/v1/completion/quality", json={"preview_id": identity, "entry_id": "0", "url": "https://ignored.test"})
    assert response.status_code == 200 and response.json()["videos"][0]["height"] == 480
    resolve.assert_awaited_once_with("https://site.test/episode")
    assert client.post("/api/v1/completion/quality", json={"preview_id": identity, "entry_id": "bad"}).status_code == 400
    with session() as db:
        assert not db.scalar(select(DownloadTask))
