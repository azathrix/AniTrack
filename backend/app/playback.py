"""Authenticated playback with opaque upstream handles and range-aware streaming."""
import asyncio
import re
import secrets
import time
from collections import OrderedDict
from urllib.parse import urljoin, urlsplit

import httpx

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from .db import session
from .download_retry import mark_watching, options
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


# Session-scoped handles prevent sharing one source's authenticated bytes with another.
_cache = OrderedDict()
_cache_bytes = 0
MAX_SEGMENT = 8 * 1024 * 1024


def remember(identity, resource, data, mime, budget):
    global _cache_bytes
    if identity not in sessions or not data or len(data) > min(MAX_SEGMENT, budget):
        return
    key = (identity, resource)
    if key in _cache:
        return
    _cache[key] = (data, mime)
    _cache_bytes += len(data)
    while _cache_bytes > budget:
        _cache_bytes -= len(_cache.popitem(last=False)[1][0])


async def prefetch(identity, value, resource):
    url, _ = value["resources"][resource]
    try:
        async with value["http"].stream("GET", url, timeout=8, headers={**value["headers"], "Accept-Encoding": "identity"}) as response:
            mime = response.headers.get("content-type", "application/octet-stream")
            if (response.status_code != 200 or "no-store" in response.headers.get("cache-control", "").lower()
                    or "html" in mime.lower() or "mpegurl" in mime.lower()
                    or response.headers.get("content-encoding", "identity") != "identity"):
                return
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > MAX_SEGMENT:
                    return
            if int(response.headers.get("content-length", len(data))) == len(data):
                remember(identity, resource, bytes(data), mime, value["budget"])
    except (httpx.HTTPError, ValueError):
        # Speculation is optional. The foreground request retains normal error handling.
        return
    finally:
        value["pending"].pop(resource, None)


def look_ahead(identity, value, resource):
    following = value["next"].get(resource)
    if following and not value["pending"] and (identity, following) not in _cache and identity in sessions:
        value["pending"][following] = asyncio.create_task(prefetch(identity, value, following))


async def prune():
    for key, value in list(sessions.items()):
        if value["expires"] <= time.monotonic():
            await close(key)


async def close_sessions():
    global _cache_bytes
    for key in list(sessions):
        await close(key)
    _cache.clear()
    _cache_bytes = 0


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
    if len(sessions) >= 32:
        raise ValueError("播放会话过多，请关闭不用的播放器后重试")
    identity = secrets.token_urlsafe(24)
    value = {"next": {}, "pending": {}, "expires": time.monotonic() + 7200, "resources": {}, "lookup": {}, "headers": {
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
                await prune()
                return new_session(media)
        except TimeoutError:
            raise ValueError("播放解析超时，请重试或换源") from None


@router.post("/sessions/{identity}/close")
async def close(identity: str):
    global _cache_bytes
    value = sessions.pop(identity, None)
    if value:
        pending = list(value["pending"].values())
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if "http" in value:
            await value["http"].aclose()
        for key in list(_cache):
            if key[0] == identity:
                _cache_bytes -= len(_cache.pop(key)[0])
    return {"ok": True}


def rewrite_manifest(text, base, identity, value):
    lines, segments = [], []
    vod = "#EXT-X-ENDLIST" in text and "#EXT-X-BYTERANGE" not in text
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            line = resource_url(identity, value, urljoin(base, line), lines[-1].startswith("#EXT-X-STREAM-INF:") if lines else False)
            if vod and not value["resources"][line.rsplit("/", 1)[1]][1]:
                segments.append(line.rsplit("/", 1)[1])
        elif line.startswith("#"):
            line = re.sub(r'URI="([^"]+)"', lambda match: 'URI="' + resource_url(identity, value, urljoin(base, match[1]),
                line.startswith(("#EXT-X-MEDIA:", "#EXT-X-I-FRAME-STREAM-INF:"))) + '"', line)
        lines.append(line)
    for index, key in enumerate(segments):
        value["next"][key] = segments[index+1] if index+1 < len(segments) else None
    return "\n".join(lines) + "\n"


@router.head("/streams/{identity}/{resource}", include_in_schema=False)
@router.get("/streams/{identity}/{resource}", response_class=StreamingResponse)
async def stream(identity: str, resource: str, request: Request):
    await prune()
    value = sessions.get(identity)
    if not value or resource not in value["resources"]:
        raise HTTPException(410, "播放地址已过期，请重新解析")
    value["expires"] = time.monotonic() + 7200
    url, playlist = value["resources"][resource]
    headers = {**value["headers"], "Accept-Encoding": "identity"}
    for name in ("Range", "If-Range"):
        if request.headers.get(name):
            headers[name] = request.headers[name]
    mark_watching()
    if "http" not in value:
        policy = options()
        value["budget"] = policy.cache_mb * 1024 * 1024
        value["http"] = client()
        policy.configure(value["http"])
    http = value["http"]
    cacheable = (request.method == "GET" and "range" not in request.headers and resource in value["next"]
                 and value["budget"] > 0)
    if cacheable:
        pending = value["pending"].get(resource)
        if pending:
            await asyncio.shield(pending)
        key = (identity, resource)
        if key in _cache:
            data, mime = _cache[key]
            _cache.move_to_end(key)
            look_ahead(identity, value, resource)
            return Response(data, headers={"Content-Type": mime, "Cache-Control": "private, no-store",
                                           "X-Content-Type-Options": "nosniff"})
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
        cacheable = cacheable and "no-store" not in upstream.headers.get("cache-control", "").lower()
        async def chunks():
            buffered = bytearray() if cacheable and upstream.status_code == 200 and "Content-Encoding" not in common else None
            try:
                async for chunk in upstream.aiter_raw():
                    if buffered is not None:
                        if len(buffered) + len(chunk) <= MAX_SEGMENT:
                            buffered.extend(chunk)
                        else:
                            buffered = None
                    yield chunk
                if buffered and int(common.get("Content-Length", len(buffered))) == len(buffered):
                    remember(identity, resource, bytes(buffered), content_type, value["budget"])
            finally:
                await upstream.aclose()
        if request.method == "HEAD":
            return Response(status_code=upstream.status_code, headers={**common, "Content-Type": content_type})
        if cacheable:
            look_ahead(identity, value, resource)
        handed_off = True
        return StreamingResponse(chunks(), status_code=upstream.status_code, media_type=content_type, headers=common)
    finally:
        if not handed_off:
            if upstream:
                await upstream.aclose()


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
    mark_watching()
    return FileResponse(path, headers={"Cache-Control": "private, no-store"})
