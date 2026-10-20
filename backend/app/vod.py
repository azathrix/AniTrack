"""Apple CMS JSON sources, sharing playback and download transport with Kazumi."""
import asyncio
import hashlib
import json
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from sqlalchemy import select

from .db import session
from .media import parse_name
from .models import ExternalIdentity, Rule
from .network import http_url, provider_config
from .resources import KazumiProvider, validate_rule


def api_url(value):
    parts = urlsplit(http_url(value.strip()))
    # Keep deployment-specific query parameters (e.g. API keys).
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k not in {"ac", "wd", "ids", "pg"}]
    return urlunsplit(parts._replace(path=parts.path.rstrip("/"), query=urlencode(query), fragment=""))


def media_kind(category):
    if re.search(r"电影|電影|片$|movie|film", category, re.I):
        return "movie"
    if re.search(r"剧|劇|连续|連續|series|tv", category, re.I):
        return "tv"
    return ""


class MacCMSProvider(KazumiProvider):
    def endpoint(self, **params):
        parts = urlsplit(api_url(self.base))
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query.update(ac="videolist", **params)
        return urlunsplit(parts._replace(query=urlencode(query)))

    async def listing(self, **params):
        response = await self.request({"url": self.endpoint(**params)}, {})
        try:
            data = response.json()
        except ValueError:
            raise ValueError("来源未返回 JSON，请检查采集接口地址") from None
        if not isinstance(data, dict) or "list" not in data or data.get("code") not in (None, 1, "1"):
            raise ValueError("来源未返回有效的影视列表")
        rows = [] if data.get("list") is None else data["list"]
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("影视列表格式无效")
        return data, rows

    def normalize(self, row):
        identity, name = str(row.get("vod_id") or ""), str(row.get("vod_name") or "").strip()
        if not identity or not name:
            return None
        poster = str(row.get("vod_pic") or "").strip()
        if poster:
            try:
                poster = http_url(urljoin(self.base, poster))
            except ValueError:
                poster = ""
        category = str(row.get("type_name") or "")
        try:
            rating = float(row.get("vod_douban_score") or 0)
        except (ValueError, TypeError):
            rating = 0
        return {"title": name, "source": self.endpoint(ids=identity), "poster": poster,
            "kind": media_kind(category), "category": category, "year": str(row.get("vod_year") or ""),
            "rating": rating if 0 < rating <= 10 else 0}

    async def browse(self, page):
        data, rows = await self.listing(pg=page)
        items = [item for row in rows if (item := self.normalize(row)) and item["kind"] in {"tv", "movie"}]
        try:
            more = page < int(data.get("pagecount") or 1)
        except (ValueError, TypeError):
            more = False
        return {"items": items, "has_more": more}

    async def search(self, keyword):
        results, seen = [], set()
        for page in range(1, 6):
            data, rows = await self.listing(wd=keyword, pg=page)
            added = 0
            for row in rows:
                identity, name = str(row.get("vod_id") or ""), str(row.get("vod_name") or "").strip()
                if not identity or not name or identity in seen:
                    continue
                seen.add(identity)
                added += 1
                results.append(self.normalize(row))
            try:
                pages = int(data.get("pagecount") or 1)
            except (ValueError, TypeError):
                pages = 1
            if not added or page >= pages or len(results) >= 100:
                break
        return results[:100]

    async def chapters(self, source):
        parts, expected = urlsplit(http_url(source)), urlsplit(api_url(self.base))
        if (parts.scheme, parts.netloc, parts.path.rstrip("/")) != (expected.scheme, expected.netloc, expected.path):
            raise ValueError("作品地址不属于当前来源，请重新搜索")
        identity = dict(parse_qsl(parts.query)).get("ids", "")
        if not identity or "," in identity:
            raise ValueError("作品地址缺少有效 ID，请重新搜索")
        _, rows = await self.listing(ids=identity)
        row = next((item for item in rows if str(item.get("vod_id")) == identity), None)
        if not row:
            raise ValueError("来源中已找不到此作品")
        names = str(row.get("vod_play_from") or "").split("$$$")
        roads = []
        for index, playlist in enumerate(str(row.get("vod_play_url") or "").split("$$$")):
            episodes, seen, labels = [], set(), {}
            road_name = names[index].strip() if index < len(names) and names[index].strip() else f"线路 {index + 1}"
            for item in playlist.split("#"):
                item = item.strip()
                if not item:
                    continue
                name, separator, value = item.partition("$")
                if not separator:
                    value, name = item, "正片"
                value = urljoin(self.base, value.strip())
                try:
                    http_url(value)
                except ValueError:
                    continue
                if value in seen:
                    continue
                seen.add(value)
                name = name.strip() or "正片"
                labels[name] = labels.get(name, 0) + 1
                # CDN tokens can change between visits. History and resolution
                # identify the selected item without depending on its media URL.
                key = hashlib.sha256(json.dumps([identity, road_name, name, labels[name]], ensure_ascii=False).encode()).hexdigest()
                episodes.append({"id": key, "title": name, "url": value, "number": len(episodes) + 1, "parsed": parse_name(name)})
            if episodes:
                roads.append({"name": road_name, "episodes": episodes})
        if not roads:
            raise ValueError("来源没有提供可播放的线路，请换源")
        # Many APIs put their embedded web player before the same media's HLS
        # line. Prefer directly playable lines so Chromium isn't needed by default.
        roads.sort(key=lambda road: not all(re.search(r"\.(?:m3u8|mp4|mkv|webm)(?:\?|$)", e["url"], re.I)
                                            for e in road["episodes"]))
        return roads


async def browse_cinema(page, kind="", catalog="", *, publish=None, limit=None):
    from .providers import TMDB
    from .source_library import source_bindings, source_key
    recommendation_error = []
    if catalog == "tmdb" or (catalog != "sources" and provider_config().get("tmdb_token")):
        try:
            results = await asyncio.wait_for(asyncio.gather(*(TMDB().popular(k, page) for k in ([kind] if kind else ["movie", "tv"]))), timeout=20)
            with session() as db:
                identities = {(i.kind, i.external_id): i.work_id for i in db.scalars(select(ExternalIdentity).where(
                    ExternalIdentity.provider == "tmdb", ExternalIdentity.scope == "work"))}
            items = [result["items"][index] for index in range(max((len(r["items"]) for r in results), default=0))
                     for result in results if index < len(result["items"])]
            return {"items": [{**item, "work_id": identities.get((item["kind"], item["external_id"]))} for item in items],
                    "has_more": any(r["has_more"] for r in results), "errors": [], "catalog": "tmdb"}
        except (httpx.HTTPError, ValueError, TimeoutError):
            # Keep pagination on one catalogue; a later failed page must be retried,
            # not spliced into unrelated source listings.
            if catalog == "tmdb":
                raise ValueError("TMDB 暂时无法加载，请重试") from None
            recommendation_error = [{"name": "TMDB", "error": "暂时无法加载"}]
    with session() as db:
        rules = [r for r in db.scalars(select(Rule).where(Rule.enabled.is_(True))) if r.document.get("provider") == "maccms"]
        bindings = source_bindings(db)
    limit = limit or asyncio.Semaphore(4)
    completed = {}

    def snapshot():
        results = [completed[r.id] for r in rules if r.id in completed]
        items = [result["items"][index] for index in range(max((len(r["items"]) for r in results), default=0))
                 for result in results if index < len(result["items"])]
        return {"items": [i for i in items if not kind or i["kind"] == kind],
                "has_more": any(r["has_more"] for r in results),
                "errors": recommendation_error + [{"name": r["name"], "error": r["error"]} for r in results if r["error"]],
                "catalog": "sources"}

    async def load(rule):
        async with limit:
            try:
                result = await asyncio.wait_for(MacCMSProvider(rule.document).browse(page), timeout=20)
                completed[rule.id] = {**result, "error": "", "name": rule.name, "items": [
                    {**item, "rule_id": rule.id, "rule_name": rule.name,
                     **bindings.get(source_key(rule.id, item["source"]), {})} for item in result["items"]]}
            except Exception:
                completed[rule.id] = {"items": [], "has_more": False, "name": rule.name, "error": "暂时无法加载"}
            if publish:
                publish(snapshot())

    await asyncio.gather(*(load(rule) for rule in rules))
    return snapshot()


def source_documents(document):
    """Import data-only API lists; TVBox Spider code is never executed."""
    tvbox = isinstance(document, dict) and "sites" in document
    rows = document if isinstance(document, list) else document.get("sites" if tvbox else "sources") if isinstance(document, dict) else None
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError("请选择 LibreTV 或 TVBox 来源列表，每次最多 100 个来源")
    documents, skipped, seen = [], [], set()
    for index, item in enumerate(rows):
        name = str(item.get("name") or f"来源 {index + 1}") if isinstance(item, dict) else f"来源 {index + 1}"
        try:
            if not isinstance(item, dict):
                raise ValueError("来源格式无效")
            raw_url = item.get("api") if tvbox else item.get("url")
            if not isinstance(raw_url, str):
                raise ValueError("缺少 API 地址")
            if tvbox and (str(item.get("searchable", 1)) == "0" or not (
                str(item.get("type")) == "1" or (item.get("type") in (None, 0, "0") and "api.php/provide/vod" in raw_url)
            )):
                raise ValueError("仅支持可搜索的 JSON 采集接口")
            if "/at/xml" in raw_url.lower():
                raise ValueError("暂不支持 XML 接口")
            url = api_url(raw_url)
            if url in seen:
                raise ValueError("重复地址")
            doc = {"provider": "maccms", "name": name, "baseURL": url}
            validate_rule(doc)
            seen.add(url)
            documents.append(doc)
        except ValueError as exc:
            skipped.append({"name": name, "reason": str(exc)})
    return documents, skipped


def install_sources(db, document):
    documents, skipped = source_documents(document)
    rules = list(db.scalars(select(Rule)))
    installed, existing = [], []
    for doc in documents:
        same = next((r for r in rules if r.document.get("provider") == "maccms" and api_url(r.document["baseURL"]) == doc["baseURL"]), None)
        if same:
            existing.append(same.name)
            continue
        if any(r.name == doc["name"] for r in rules):
            skipped.append({"name": doc["name"], "reason": "名称已存在，请改名后添加"})
            continue
        rule = Rule(name=doc["name"], document=doc)
        db.add(rule)
        rules.append(rule)
        installed.append(doc["name"])
    return {"installed": installed, "existing": existing, "skipped": skipped}
