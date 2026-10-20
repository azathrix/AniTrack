"""Authenticated playback with opaque upstream handles and range-aware streaming."""
import asyncio
import re
import secrets
import time
from urllib.parse import urljoin, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from .db import session
from .media import VIDEO_EXTENSIONS
from .models import MediaFile, Rule
from .network import client, http_url
from .paths import checked_path
from .resources import resource_provider
from .security import require_admin

router = APIRouter(prefix="/api/v1/playback", dependencies=[Depends(require_admin)])
sessions = {}
resolve_slots = asyncio.Semaphore(2)


class PlaybackInput(BaseModel):
    rule_id: str
    source: str = Field(max_length=4096)
    road: int = Field(ge=0)
    episode: int = Field(ge=0)
    road_name: str = ""
    episode_url: str = Field(default="", max_length=4096)
    episode_id: str = Field(default="", max_length=128)


def prune():
    for key, value in list(sessions.items()):
        if value["expires"] <= time.monotonic():
            sessions.pop(key, None)


def resource_url(identity, value, url, playlist=False):
    http_url(url)
    existing = value["lookup"].get((url, playlist))
    if existing is None:
        if len(value["resources"]) >= 20000:
            raise ValueError("播放列表过大")
        existing = secrets.token_urlsafe(12)
        value["resources"][existing] = (url, playlist)
        value["lookup"][(url, playlist)] = existing
    return f"/api/v1/playback/streams/{identity}/{existing}"


def new_session(media):
    prune()
    if len(sessions) >= 32:
        raise ValueError("播放会话过多，请关闭不用的播放器后重试")
    identity = secrets.token_urlsafe(24)
    value = {"expires": time.monotonic() + 7200, "resources": {}, "lookup": {}, "headers": {
        str(k): str(v) for k, v in media.get("headers", {}).items()
        if "\r" not in str(k) + str(v) and "\n" not in str(k) + str(v)
        and str(k).lower() not in {"host", "range", "content-length", "accept-encoding"}}}
    hls = media.get("type") == "hls" or ".m3u8" in urlsplit(media["url"]).path.lower()
    url = resource_url(identity, value, media["url"], hls)
    sessions[identity] = value
    return {"session_id": identity, "url": url, "type": "m3u8" if hls else "auto"}


@router.post("/resolve")
async def resolve(data: PlaybackInput):
    with session() as db:
        rule = db.get(Rule, data.rule_id)
        if not rule or not rule.enabled:
            raise ValueError("来源不存在或已停用")
        document = rule.document
    async with resolve_slots:
        try:
            async with asyncio.timeout(95):
                provider = resource_provider(document)
                roads = await provider.chapters(http_url(data.source))
                if data.road >= len(roads):
                    raise ValueError("线路或剧集已变化，请重新选择")
                road = roads[data.road]
                if data.road_name and road["name"] != data.road_name:
                    raise ValueError("线路已变化，请重新选择")
                episodes = road["episodes"]
                if data.episode_id:
                    episode = next((item for item in episodes if item.get("id") == data.episode_id), None)
                else:
                    episode = next((item for item in episodes if item["url"] == data.episode_url), None) if data.episode_url else (episodes[data.episode] if data.episode < len(episodes) else None)
                if not episode:
                    raise ValueError("剧集已变化，请重新选择")
                media = await provider.resolve(episode["url"])
                return new_session(media)
        except TimeoutError:
            raise ValueError("播放解析超时，请重试或换源") from None


@router.post("/sessions/{identity}/close")
def close(identity: str):
    sessions.pop(identity, None)
    return {"ok": True}


def rewrite_manifest(text, base, identity, value):
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            line = resource_url(identity, value, urljoin(base, line), lines[-1].startswith("#EXT-X-STREAM-INF:") if lines else False)
        elif line.startswith("#"):
            line = re.sub(r'URI="([^"]+)"', lambda match: 'URI="' + resource_url(identity, value, urljoin(base, match[1]),
                line.startswith(("#EXT-X-MEDIA:", "#EXT-X-I-FRAME-STREAM-INF:"))) + '"', line)
        lines.append(line)
    return "\n".join(lines) + "\n"


@router.head("/streams/{identity}/{resource}", include_in_schema=False)
@router.get("/streams/{identity}/{resource}", response_class=StreamingResponse)
async def stream(identity: str, resource: str, request: Request):
    prune()
    value = sessions.get(identity)
    if not value or resource not in value["resources"]:
        raise HTTPException(410, "播放地址已过期，请重新解析")
    value["expires"] = time.monotonic() + 7200
    url, playlist = value["resources"][resource]
    headers = {**value["headers"], "Accept-Encoding": "identity"}
    for name in ("Range", "If-Range"):
        if request.headers.get(name):
            headers[name] = request.headers[name]
    http = client()
    upstream = None
    handed_off = False
    try:
        upstream = await http.send(http.build_request(request.method, url, headers=headers), stream=True)
        if upstream.status_code not in {200, 206, 416}:
            raise HTTPException(502, "来源播放失败，请重新解析或换源")
        content_type = upstream.headers.get("content-type", "application/octet-stream")
        common = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
        if request.method == "GET" and upstream.status_code != 416 and (playlist or "mpegurl" in content_type.lower() or urlsplit(str(upstream.url)).path.endswith(".m3u8")):
            body = bytearray()
            async for chunk in upstream.aiter_bytes():
                body.extend(chunk)
                if len(body) > 2 * 1024 * 1024:
                    raise HTTPException(502, "播放列表过大")
            text = body.decode("utf-8-sig")
            if not text.lstrip().startswith("#EXTM3U"):
                raise HTTPException(502, "播放列表失效，请重新解析")
            return Response(rewrite_manifest(text, str(upstream.url), identity, value), media_type="application/vnd.apple.mpegurl", headers=common)
        if "text/html" in content_type.lower():
            raise HTTPException(502, "来源返回了网页，请重新解析或换源")
        common.update({key: upstream.headers[key] for key in ("Content-Length", "Content-Range", "Accept-Ranges", "Content-Encoding", "ETag", "Last-Modified") if key in upstream.headers})
        async def chunks():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                await upstream.aclose()
                await http.aclose()
        if request.method == "HEAD":
            return Response(status_code=upstream.status_code, headers={**common, "Content-Type": content_type})
        handed_off = True
        return StreamingResponse(chunks(), status_code=upstream.status_code, media_type=content_type, headers=common)
    finally:
        if not handed_off:
            if upstream:
                await upstream.aclose()
            await http.aclose()


@router.head("/files/{identity}", include_in_schema=False)
@router.get("/files/{identity}", response_class=FileResponse)
def local_file(identity: str):
    with session() as db:
        media = db.get(MediaFile, identity)
        if not media or media.state == "missing":
            raise HTTPException(404, "文件不存在")
        path = checked_path(media.path, True)
    if path.suffix.lower() not in VIDEO_EXTENSIONS or not path.is_file():
        raise ValueError("该文件不可播放")
    return FileResponse(path, headers={"Cache-Control": "private, no-store"})
