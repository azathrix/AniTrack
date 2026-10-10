"""Bounded torrent inspection; preview never contacts a download client."""
import base64
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

from .models import TorrentPreview
from .network import client, http_url

MAX_TORRENT = 8 * 1024 * 1024


def decode(content):
    if not content or len(content) > MAX_TORRENT:
        raise ValueError("请选择不超过 8 MB 的种子文件")
    position, nodes = 0, 0

    def read(depth=0):
        nonlocal position, nodes
        nodes += 1
        if depth > 40 or nodes > 200000 or position >= len(content):
            raise ValueError("种子结构无效或过于复杂")
        marker = content[position:position + 1]
        if marker == b"i":
            end = content.index(b"e", position)
            value = int(content[position + 1:end])
            position = end + 1
            return value
        if marker in {b"l", b"d"}:
            position += 1
            result = [] if marker == b"l" else {}
            while position < len(content) and content[position:position + 1] != b"e":
                value = read(depth + 1)
                if marker == b"l":
                    result.append(value)
                else:
                    if not isinstance(value, bytes) or value in result:
                        raise ValueError("种子字典无效")
                    result[value] = read(depth + 1)
            if position >= len(content):
                raise ValueError("种子不完整")
            position += 1
            return result
        end = content.index(b":", position)
        size = int(content[position:end])
        if size < 0 or end + 1 + size > len(content):
            raise ValueError("种子字符串无效")
        position = end + 1 + size
        return content[end + 1:position]

    try:
        result = read()
        if position != len(content) or not isinstance(result, dict):
            raise ValueError("种子结构无效")
        return result
    except (ValueError, TypeError, IndexError, OverflowError) as exc:
        raise ValueError("无法解析种子文件，请选择完整的 .torrent 文件") from exc


def inspect_torrent(content):
    document = decode(content)
    info = document.get(b"info")
    if not isinstance(info, dict):
        raise ValueError("种子缺少文件信息")

    def segment(value):
        if not isinstance(value, bytes):
            raise ValueError("种子文件名无效")
        text = value.decode("utf-8", errors="replace")
        if text in {"", ".", ".."} or any(c in text for c in "/\\\x00:"):
            raise ValueError("种子包含不安全的文件路径")
        return text

    name = segment(info.get(b"name.utf-8", info.get(b"name")))
    files = []

    def add(parts, item):
        if not isinstance(item, dict) or not isinstance(item.get(b"attr", b""), bytes):
            raise ValueError("种子文件信息无效")
        size = item.get(b"length")
        if not isinstance(size, int) or size < 0 or b"l" in item.get(b"attr", b""):
            raise ValueError("种子包含无效大小或符号链接")
        if b"p" in item.get(b"attr", b""):
            return
        path = str(PurePosixPath(*parts))
        files.append({"id": len(files), "path": path, "size": size})

    if b"files" in info:
        if not isinstance(info[b"files"], list):
            raise ValueError("种子文件列表无效")
        for item in info[b"files"]:
            if not isinstance(item, dict):
                raise ValueError("种子文件信息无效")
            parts = item.get(b"path.utf-8", item.get(b"path"))
            if not isinstance(parts, list) or not parts:
                raise ValueError("种子文件路径无效")
            add([name, *[segment(part) for part in parts]], item)
    elif b"file tree" in info:
        def walk(tree, path):
            if not isinstance(tree, dict):
                raise ValueError("种子文件树无效")
            for key, value in tree.items():
                if key == b"":
                    add(path, value)
                else:
                    walk(value, [*path, segment(key)])
        walk(info[b"file tree"], [name])
    else:
        add([name], info)
    if not files or len(files) > 10000 or len({f["path"] for f in files}) != len(files):
        raise ValueError("种子文件列表为空、重复或超过 10000 个文件")
    return name, files


def create_preview(db, content):
    name, files = inspect_torrent(content)
    preview = TorrentPreview(name=name, files=files, uri="torrent:" + base64.b64encode(content).decode(),
        expires_at=(datetime.now(timezone.utc) + timedelta(hours=24)).isoformat())
    db.add(preview)
    db.flush()
    return {"preview_id": preview.id, "name": name, "files": files, "size": sum(f["size"] for f in files),
            "uri": preview.uri}


async def fetch_torrent(url):
    http_url(url)
    content = bytearray()
    async with client() as http:
        async with http.stream("GET", url) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > MAX_TORRENT:
                    raise ValueError("种子文件超过 8 MB")
    return bytes(content)
