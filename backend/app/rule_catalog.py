"""Kazumi's maintained index and explicit, user-selected rule installation."""
import hashlib
import json
import time
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import httpx
from sqlalchemy import select

from .config import settings
from .db import get_setting, session, set_setting
from .models import Rule, now
from .network import client, http_url
from .resources import validate_rule

REPOSITORY_URL = "https://github.com/Predidit/KazumiRules"


def rule_url(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("规则地址必须是 HTTP 或 HTTPS 地址")
    parts = urlsplit(http_url(value.strip()))
    segments = parts.path.split("/")
    if parts.hostname == "github.com" and len(segments) > 4 and segments[3] == "blob":
        return urlunsplit(("https", "raw.githubusercontent.com", "/".join(segments[:3] + segments[4:]), "", ""))
    return urlunsplit(parts._replace(fragment=""))


async def read_json(url: str):
    async with client() as http:
        async with http.stream("GET", rule_url(url)) as response:
            response.raise_for_status()
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > 4 * 1024 * 1024:
                    raise ValueError("规则文件超过 4 MB")
    try:
        return json.loads(bytes(content))
    except (ValueError, UnicodeDecodeError):
        raise ValueError("来源没有返回有效 JSON，请检查规则文件地址") from None


def catalog_entries(document, index_url):
    if not isinstance(document, list):
        raise ValueError("规则仓库索引必须是 JSON 数组")
    result, names = [], set()
    for item in document:
        if not isinstance(item, dict) or item.get("deprecated"):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip() or name in {".", ".."} or any(c in name for c in "/\\\x00"):
            raise ValueError("规则仓库包含无效的规则名称")
        if name in names:
            continue
        names.add(name)
        result.append({"name": name, "version": str(item.get("version", "")),
            "author": str(item.get("author", "")), "last_update": item.get("lastUpdate"),
            "anti_crawler": bool(item.get("antiCrawlerEnabled")),
            "source_url": urljoin(index_url, quote(name, safe="") + ".json")})
    return result


async def get_catalog(refresh=False):
    index_url = rule_url(settings().rule_catalog_url)
    cache_key = "rule_catalog:" + hashlib.sha256(index_url.encode()).hexdigest()
    with session() as db:
        cached = get_setting(db, cache_key)
    warning = ""
    if refresh or not cached or time.time() - cached.get("timestamp", 0) > 3600:
        try:
            entries = catalog_entries(await read_json(index_url), index_url)
            cached = {"entries": entries, "timestamp": time.time(), "fetched_at": now()}
            with session() as db:
                set_setting(db, cache_key, cached)
        except (httpx.HTTPError, ValueError):
            if not cached:
                raise
            warning = "暂时无法更新仓库，正在显示上次成功获取的列表。可检查网络代理后重试。"
    with session() as db:
        installed = list(db.scalars(select(Rule)))
    entries = []
    for entry in cached["entries"]:
        same_source = next((r for r in installed if r.source_url and rule_url(r.source_url) == entry["source_url"]), None)
        same_name = next((r for r in installed if r.name == entry["name"]), None)
        state = "available"
        if same_source:
            state = "installed" if str(same_source.document.get("version", "")) == entry["version"] else "update_available"
        elif same_name:
            state = "name_conflict"
        entries.append({**entry, "state": state, "installed_id": same_source.id if same_source else None,
            "installed_version": str(same_source.document.get("version", "")) if same_source else None})
    return {"entries": entries, "index_url": index_url, "repository_url": REPOSITORY_URL,
            "fetched_at": cached["fetched_at"], "warning": warning}


def install_document(db, document, source_url=""):
    validate_rule(document)
    source_url = rule_url(source_url) if source_url else ""
    source_rule = db.scalar(select(Rule).where(Rule.source_url == source_url)) if source_url else None
    named_rule = db.scalar(select(Rule).where(Rule.name == document["name"]))
    if named_rule and (not source_rule or named_rule.id != source_rule.id):
        if named_rule.document == document and named_rule.source_url == source_url:
            return named_rule
        raise ValueError("同名规则已安装且来源不同，请先在已安装列表中编辑或改名")
    rule = source_rule
    if rule:
        rule.name, rule.document = document["name"], document
    else:
        rule = Rule(name=document["name"], document=document, source_url=source_url)
        db.add(rule)
    db.flush()
    return rule


async def install_from_catalog(name: str):
    catalog = await get_catalog()
    entry = next((r for r in catalog["entries"] if r["name"] == name), None)
    if not entry:
        raise ValueError("该规则不在当前仓库索引中，请刷新列表")
    document = await read_json(entry["source_url"])
    validate_rule(document)
    if document["name"] != name:
        raise ValueError("规则文件名称与仓库索引不一致，未安装")
    with session() as db:
        return install_document(db, document, entry["source_url"])
