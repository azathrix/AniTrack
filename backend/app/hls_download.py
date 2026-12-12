"""Durable VOD fragments. Only complete fragments enter the local mux playlist."""
import asyncio
import hashlib
import json
import os
import re
import shutil
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from pathlib import PurePosixPath

import httpx

from .download_retry import IncompleteDownload, TRANSIENT, options, retry_delay, server_delay
from .network import client, http_url


def attributes(line):
    return {m[1]: m[2].strip('"') for m in re.finditer(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', line.partition(":")[2])}


def canonical(url):
    value = urlsplit(url)
    # Keep episode/content selectors; only expiring authentication parameters
    # may change while reusing already downloaded fragments.
    transient = {"token", "sign", "signature", "expires", "expire", "auth_key", "wssecret", "wstime",
        "x-amz-signature", "x-amz-date", "x-amz-expires", "x-amz-security-token", "x-amz-credential"}
    query = urlencode([(key, val) for key, val in parse_qsl(value.query, keep_blank_values=True) if key.lower() not in transient])
    return urlunsplit((value.scheme, value.netloc, value.path, query, ""))


def atomic_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


class Playlist:
    def __init__(self, http, headers, cache):
        self.http, self.headers, self.cache = http, headers, cache
        self.resources, self.playlists, self.lookup = [], [], {}

    def resource(self, url, byte_range=None, key=False, suffix=None):
        http_url(url)
        if len(self.resources) >= 20000:
            raise ValueError("播放列表过大")
        resource = {"url": url, "range": byte_range, "key": key}
        # Maps and encryption keys are commonly repeated on many fragments.
        identity = (url, tuple(byte_range or ()), key)
        if identity in self.lookup:
            return self.lookup[identity]
        extension = PurePosixPath(urlsplit(url).path).suffix.lower()
        if extension not in {".ts", ".m4s", ".mp4", ".aac", ".ac3", ".vtt", ".webvtt"}:
            extension = suffix or ".ts"
        name = f"{len(self.resources):06d}{'.key' if key else extension}"
        self.resources.append({**resource, "name": name})
        self.lookup[identity] = name
        return name

    async def read(self, url, depth=0):
        if depth > 4:
            raise ValueError("播放列表嵌套过深")
        http_url(url)
        async with self.http.stream("GET", url, headers=self.headers) as response:
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > 2 * 1024 * 1024:
                    raise ValueError("播放列表过大")
            base = str(response.url)
        lines = [line.strip() for line in body.decode("utf-8-sig").splitlines() if line.strip()]
        if not lines or lines[0] != "#EXTM3U":
            raise ValueError("来源未返回 HLS 播放列表")
        variants = [(attributes(line), lines[i + 1]) for i, line in enumerate(lines[:-1]) if line.startswith("#EXT-X-STREAM-INF:")]
        name = f"playlist-{len(self.playlists)}.m3u8"
        result = {"name": name, "lines": []}
        self.playlists.append(result)
        if variants:
            variant, path = max(variants, key=lambda item: int(item[0].get("BANDWIDTH", "0")))
            video = await self.read(urljoin(base, path), depth + 1)
            output = ["#EXTM3U", "#EXT-X-VERSION:7"]
            groups = []
            for kind in ("AUDIO", "SUBTITLES"):
                candidates = [attributes(line) for line in lines if line.startswith("#EXT-X-MEDIA:")
                    and attributes(line).get("TYPE") == kind and attributes(line).get("GROUP-ID") == variant.get(kind)]
                if candidates:
                    chosen = next((item for item in candidates if item.get("DEFAULT") == "YES"), candidates[0])
                    if chosen.get("URI"):
                        local = await self.read(urljoin(base, chosen["URI"]), depth + 1)
                        output.append(f'#EXT-X-MEDIA:TYPE={kind},GROUP-ID="{kind}",NAME="{kind}",DEFAULT=YES,AUTOSELECT=YES,URI="{local}"')
                        groups.append(f'{kind}="{kind}"')
            output += ["#EXT-X-STREAM-INF:BANDWIDTH=" + variant.get("BANDWIDTH", "1") + ("," + ",".join(groups) if groups else ""), video]
            result["lines"] = output
            return name
        if "#EXT-X-ENDLIST" not in lines:
            raise ValueError("该来源是直播或尚未完成的播放列表，暂不能保存为剧集")
        output, pending_range, previous_url, previous_end = [], None, None, None
        fragment_suffix = ".ts"
        for line in lines:
            if line.startswith("#EXT-X-BYTERANGE:"):
                pending_range = line.partition(":")[2]
            elif line.startswith(("#EXT-X-KEY:", "#EXT-X-MAP:")):
                attrs = attributes(line)
                key = line.startswith("#EXT-X-KEY:")
                if key and attrs.get("METHOD") == "NONE":
                    output.append("#EXT-X-KEY:METHOD=NONE")
                    continue
                if key and (attrs.get("METHOD") != "AES-128" or attrs.get("KEYFORMAT", "identity") != "identity"):
                    raise ValueError("该来源的加密格式不支持下载")
                if not attrs.get("URI") or (key and "IV" in attrs and not re.fullmatch(r"0[xX][0-9a-fA-F]{1,32}", attrs["IV"])):
                    raise ValueError("HLS 分片信息无效")
                url = urljoin(base, attrs.get("URI", ""))
                byte_range = self.byte_range(attrs.get("BYTERANGE"), None)
                local = self.resource(url, byte_range, key, ".mp4")
                if key:
                    output.append(f'#EXT-X-KEY:METHOD=AES-128,URI="{local}"' + (",IV=" + attrs["IV"] if "IV" in attrs else ""))
                else:
                    fragment_suffix = ".m4s"
                    output.append(f'#EXT-X-MAP:URI="{local}"')
            elif not line.startswith("#"):
                url = urljoin(base, line)
                byte_range = self.byte_range(pending_range, previous_end if previous_url == url else None)
                output.append(self.resource(url, byte_range, suffix=fragment_suffix))
                previous_url, previous_end = url, sum(byte_range) if byte_range else None
                pending_range = None
            elif line == "#EXTM3U" or line.startswith(("#EXTINF:", "#EXT-X-VERSION:", "#EXT-X-TARGETDURATION:",
                    "#EXT-X-MEDIA-SEQUENCE:", "#EXT-X-DISCONTINUITY", "#EXT-X-ENDLIST", "#EXT-X-PLAYLIST-TYPE:",
                    "#EXT-X-INDEPENDENT-SEGMENTS", "#EXT-X-PROGRAM-DATE-TIME:", "#EXT-X-GAP")):
                output.append(line)
            elif line.startswith("#EXT-X-DEFINE:"):
                raise ValueError("该来源使用了暂不支持的播放列表变量")
        result["lines"] = output
        return name

    @staticmethod
    def byte_range(value, previous_end):
        if not value:
            return None
        length, _, offset = value.partition("@")
        start = int(offset) if offset else previous_end
        if start is None or start < 0 or int(length) <= 0:
            raise ValueError("HLS 分片范围无效")
        return [start, int(length)]


class FragmentFailure(Exception):
    """One retry round per playlist. Verified resources stay in the checkpoint."""
    def __init__(self, errors, received, total):
        self.received, self.total = received, total
        super().__init__("分片下载中断")
        self.errors = errors


async def prepare_hls(uri, headers, cache, progress):
    cache.mkdir(parents=True, exist_ok=True)
    headers = {k: v for k, v in headers.items() if k.lower() not in {"range", "accept-encoding", "content-length"}}
    headers["Accept-Encoding"] = "identity"
    async with client() as http:
        policy = options()
        policy.configure(http)
        parser = Playlist(http, headers, cache)
        main = await parser.read(uri)
        shape = {"playlists": parser.playlists, "resources": [{**r, "url": canonical(r["url"])} for r in parser.resources]}
        signature = hashlib.sha256(json.dumps(shape, sort_keys=True).encode()).hexdigest()
        checkpoint_path = cache / "checkpoint.json"
        checkpoint = json.loads(checkpoint_path.read_text()) if checkpoint_path.exists() else {"signature": signature, "files": {}}
        if checkpoint["signature"] != signature:
            raise ValueError("来源的分片列表已变化，已保留原进度；请重新选择资源")
        atomic_json(checkpoint_path, checkpoint)
        received, completed, transferred = 0, 0, 0
        total = len(parser.resources)
        pending, active, errors = [], {}, {}
        for resource in parser.resources:
            name = resource["name"]
            path = cache / name
            size = checkpoint["files"].get(name)
            if size and path.exists() and path.stat().st_size == size and not resource["key"]:
                received += size
                completed += 1
            else:
                pending.append(resource)
        progress(received, completed, total, transferred)

        async def fetch(resource):
            nonlocal received, completed, transferred
            name = resource["name"]
            path = cache / name
            request_headers = dict(headers)
            if resource["range"]:
                start, length = resource["range"]
                request_headers["Range"] = f"bytes={start}-{start + length - 1}"
            temp = path.with_suffix(".part")
            async with http.stream("GET", resource["url"], headers=request_headers) as response:
                response.raise_for_status()
                if "text/html" in response.headers.get("content-type", "").lower():
                    raise IncompleteDownload("来源返回网页，无法保存分片")
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise ValueError("下载源返回压缩分片，无法安全保存")
                if resource["range"] and (response.status_code != 206 or response.headers.get("content-range", "").split("/")[0]
                        != f"bytes {start}-{start + length - 1}"):
                    raise ValueError("下载源未返回正确的 HLS 分片范围")
                expected = int(response.headers.get("content-length", 0))
                if shutil.disk_usage(cache).free < expected + 16 * 1024 * 1024:
                    raise ValueError("下载目录空间不足")
                written = 0
                with temp.open("wb") as stream:
                    async for chunk in response.aiter_bytes(256 * 1024):
                        stream.write(chunk)
                        written += len(chunk)
                        transferred += len(chunk)
                        if resource["key"] and written > 16:
                            raise ValueError("HLS 密钥无效")
                        active[name] = written
                        progress(received + sum(active.values()), completed, total, transferred)
                if not written or (expected and written != expected) or (resource["range"] and written != length):
                    raise IncompleteDownload("HLS 分片不完整，请重试")
                if resource["key"] and (written != 16 or (path.exists() and path.read_bytes() != temp.read_bytes())):
                    raise ValueError("HLS 密钥已变化或无效，无法继续已有下载")
            os.replace(temp, path)
            checkpoint["files"][resource["name"]] = written
            active.pop(name, None)
            received += written
            completed += 1
            progress(received + sum(active.values()), completed, total, transferred)

        # Start conservatively. Isolated failures go to the next round, while
        # origin-wide errors stop issuing requests until the connection recovers.
        width = min(2, policy.parallelism())
        cursor = 0
        while cursor < len(pending):
            width = min(width, policy.parallelism())
            batch = pending[cursor:cursor + width]
            cursor += len(batch)
            try:
                results = await asyncio.gather(*(fetch(r) for r in batch), return_exceptions=True)
            finally:
                atomic_json(checkpoint_path, checkpoint)
            failed = 0
            throttled = False
            for resource, error in zip(batch, results):
                if not isinstance(error, BaseException):
                    continue
                active.pop(resource["name"], None)
                if not isinstance(error, TRANSIENT):
                    raise error
                if isinstance(error, httpx.HTTPStatusError):
                    if error.response.status_code in {401, 403, 404, 410}:
                        raise error
                    if retry_delay(error, 0) is None and not server_delay(error):
                        raise error
                    throttled |= error.response.status_code in {429, 503} or bool(server_delay(error))
                errors[resource["name"]] = error
                failed += 1
            if throttled or (failed == len(batch) and len(errors) >= 2):
                break
            width = max(1, width // 2) if failed else min(policy.parallelism(), width + 2)
        if errors:
            raise FragmentFailure(errors, received, total)
        for playlist in parser.playlists:
            (cache / playlist["name"]).write_text("\n".join(playlist["lines"]) + "\n", encoding="utf-8")
        return cache / main
