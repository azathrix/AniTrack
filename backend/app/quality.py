"""On-demand source inspection. Never enqueue downloads or estimate HLS file size."""
import asyncio
import json
import shutil

import httpx

from .db import get_setting, session
from .network import client, http_url

slots = asyncio.Semaphore(2)


async def inspect_media(media):
    url = http_url(media["url"])
    headers = {str(k): str(v) for k, v in media.get("headers", {}).items()
        if "\r" not in str(k) + str(v) and "\n" not in str(k) + str(v)}
    result = {"videos": [], "size": None}
    hls = media.get("type") == "hls" or ".m3u8" in url.lower()
    if not hls:
        try:
            async with client() as http:
                response = await http.head(url, headers=headers, timeout=8)
                content_type = response.headers.get("content-type", "").lower()
                length = response.headers.get("content-length", "")
                if response.status_code == 200 and length.isdigit() and int(length) > 0 and (
                    content_type.startswith("video/") or content_type.startswith("application/octet-stream")):
                    result["size"] = int(length)
        except httpx.HTTPError:
            pass
    if not shutil.which("ffprobe"):
        return {**result, "warning": "ffprobe 不可用"}
    args = ["ffprobe", "-v", "error", "-rw_timeout", "8000000", "-protocol_whitelist", "http,https,tcp,tls,crypto",
        "-probesize", "1048576", "-analyzeduration", "3000000", "-read_intervals", "%+#1",
        "-select_streams", "v", "-show_entries", "stream=width,height,codec_name:format=format_name", "-of", "json"]
    with session() as db:
        proxy = get_setting(db, "network").get("proxy")
    if proxy:
        args += ["-http_proxy", proxy]
    if headers:
        args += ["-headers", "".join(f"{key}: {value}\r\n" for key, value in headers.items())]
    process = await asyncio.create_subprocess_exec(*args, "-i", url,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, _ = await asyncio.wait_for(process.communicate(), 20)
        if process.returncode != 0:
            return {**result, "warning": "暂时无法读取画质"}
        data = json.loads(out)
        if "hls" in data.get("format", {}).get("format_name", ""):
            result["size"] = None
        for stream in data.get("streams", []):
            video = {key: stream.get(key) for key in ("width", "height", "codec_name")}
            if video["width"] and video["height"] and video not in result["videos"]:
                result["videos"].append(video)
        return result
    except (TimeoutError, json.JSONDecodeError):
        return {**result, "warning": "检测超时，可重试"}
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
