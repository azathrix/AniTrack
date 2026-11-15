"""Byte-range downloads with prefix verification for servers without range support."""
import re
import shutil

from .download_retry import IncompleteDownload
from .network import client, http_url


async def fetch_video(uri, headers, path, checkpoint, save, progress):
    http_url(uri)
    offset = path.stat().st_size if path.exists() else 0
    request_headers = {k: v for k, v in headers.items() if k.lower() not in {
        "range", "if-range", "accept-encoding", "content-length"}}
    request_headers["Accept-Encoding"] = "identity"
    # Re-read a small overlap even with validators: a bad CDN must not silently
    # append a different file. Without validators a full prefix is verified.
    validator = checkpoint.get("etag") or checkpoint.get("modified")
    start = max(0, offset - 65536) if validator else 0
    if offset:
        request_headers["Range"] = f"bytes={start}-"
        if validator:
            request_headers["If-Range"] = validator
    async with client() as http:
        async with http.stream("GET", uri, headers=request_headers) as response:
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity") != "identity":
                raise ValueError("下载源返回压缩内容，无法安全续传")
            length = int(response.headers.get("content-length", 0))
            position, total = 0, length
            if response.status_code == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("content-range", ""))
                if not match or int(match[1]) != start or int(match[2]) != int(match[3]) - 1:
                    raise ValueError("下载源返回了错误的续传范围")
                position, total = int(match[1]), int(match[3])
            elif response.status_code != 200:
                raise ValueError("下载源未返回有效的视频内容")
            etag = response.headers.get("etag", "")
            if etag.startswith("W/"):
                etag = ""
            modified = response.headers.get("last-modified", "")
            if offset and ((total and total < offset) or (total and checkpoint.get("total") and total != checkpoint["total"])
                    or (etag and checkpoint.get("etag") and etag != checkpoint["etag"])
                    or (not etag and modified and checkpoint.get("modified") and modified != checkpoint["modified"])):
                raise ValueError("下载源内容已变化，已保留原进度；请重新选择资源")
            if total and shutil.disk_usage(path.parent).free < max(0, total - offset) + 16 * 1024 * 1024:
                raise ValueError("下载目录空间不足")
            save({"etag": etag, "modified": modified, "total": total})
            received, transferred = offset, 0
            try:
                with path.open("r+b" if path.exists() else "w+b") as stream:
                    stream.seek(position)
                    async for chunk in response.aiter_bytes(256 * 1024):
                        transferred += len(chunk)
                        overlap = min(len(chunk), max(0, offset - position))
                        if overlap and stream.read(overlap) != chunk[:overlap]:
                            raise ValueError("下载源内容已变化，无法拼接已有文件；请重新选择资源")
                        if overlap < len(chunk):
                            stream.write(chunk[overlap:])
                        position += len(chunk)
                        received = max(received, position)
                        progress(received, total, transferred, "校验已有数据" if position < offset else "下载中")
                if position < offset or (total and total != position):
                    raise IncompleteDownload("下载内容不完整，请重试")
            finally:
                # File close/flush precedes the persistent checkpoint, including cancellation.
                progress(path.stat().st_size if path.exists() else 0, total, transferred, "下载中", force=True)
