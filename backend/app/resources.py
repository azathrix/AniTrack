import base64
import binascii
import hashlib
import html as html_entities
import json
import re
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

import feedparser
import httpx
from jsonpath_ng import parse as jsonpath
from lxml import etree, html
from sqlalchemy import select

from .config import settings
from .db import session
from .media import parse_name
from .models import Feed, Resource, now
from .network import bounded_request, client, http_url


def resource_key(uri):
    if uri.startswith("magnet:"):
        hashes = parse_qs(urlsplit(uri).query).get("xt", [])
        for value in hashes:
            if value.lower().startswith("urn:btih:"):
                import base64
                identity = value.rsplit(":", 1)[-1]
                if len(identity) == 32:
                    identity = base64.b32decode(identity.upper()).hex()
                return "btih:" + identity.lower()
        if hashes:
            return sorted(hashes)[0].lower()
    return hashlib.sha256(uri.encode()).hexdigest()


def values(document, path):
    return [match.value for match in jsonpath(path).find(document)] if path else []


def first(document, path, fallback=""):
    found = values(document, path)
    return found[0] if found else fallback


def substitute(value, context):
    if isinstance(value, dict):
        return {k: substitute(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, context) for v in value]
    if not isinstance(value, str):
        return value
    return re.sub(r"@([a-zA-Z][a-zA-Z0-9_]*)", lambda m: str(context.get(m[1], m[0])), value)


def validate_rule(rule):
    if not isinstance(rule, dict):
        raise ValueError("规则文件必须是一个 JSON 对象")
    for key in ["name", "baseURL"]:
        if not isinstance(rule.get(key), str) or not rule[key].strip():
            raise ValueError(f"规则缺少 {key}")
    http_url(rule["baseURL"])
    if rule.get("provider") == "maccms":
        if not isinstance(rule.get("headers", {}), dict) or any(
            not isinstance(k, str) or not isinstance(v, str) or "\r" in k + v or "\n" in k + v
            for k, v in rule.get("headers", {}).items()
        ):
            raise ValueError("请求头格式无效")
        return {"json_api": True, "warnings": []}
    if rule.get("provider", "kazumi") != "kazumi":
        raise ValueError("不支持的来源类型")
    for section in ["search", "chapter"]:
        mode = rule.get(section + "Mode", "xpath")
        if mode not in {"xpath", "api"}:
            raise ValueError(f"不支持的 {section} 模式：{mode}")
        if mode == "api":
            config = rule.get(section + "ApiConfig")
            if not isinstance(config, dict) or not isinstance(config.get("request"), dict) or not isinstance(config["request"].get("url"), str) or not config["request"]["url"].strip():
                raise ValueError(f"规则缺少 {section} API 请求地址")
        if mode == "xpath":
            keys = ["searchURL", "searchList", "searchName", "searchResult"] if section == "search" else ["chapterRoads", "chapterResult"]
            for key in keys:
                if not isinstance(rule.get(key), str) or not rule[key].strip():
                    raise ValueError(f"规则缺少 {key}")
                if key != "searchURL":
                    try:
                        etree.XPath(rule[key])
                    except etree.XPathError:
                        raise ValueError(f"规则的 {key} XPath 表达式无效") from None
    if rule.get("chapterMode") == "api" and rule.get("chapterApiConfig", {}).get("format", "nested") != "nested":
        raise ValueError("当前支持嵌套 JSON 选集格式")
    warnings = []
    if rule.get("adBlocker"):
        warnings.append("不修改 HLS 广告分片，保留原始媒体内容")
    if rule.get("antiCrawlerEnabled") or (isinstance(rule.get("antiCrawlerConfig"), dict) and rule["antiCrawlerConfig"].get("enabled")):
        warnings.append("验证码需要在来源站点处理，不执行规则中的验证码脚本")
    return {"xpath": True, "json_api": True, "browser": bool(settings().resolver_url), "warnings": warnings}


class KazumiProvider:
    def __init__(self, document):
        validate_rule(document)
        self.rule = document
        self.base = document["baseURL"]
        self.headers = {"User-Agent": document.get("userAgent") or settings().user_agent,
                        "Referer": document.get("referer") or self.base,
                        **document.get("headers", {})}
        if document.get("cookie"):
            self.headers["Cookie"] = document["cookie"]

    async def request(self, config, context):
        config = substitute(config, context)
        url = http_url(urljoin(self.base, config["url"]))
        body_type = config.get("bodyType", "json")
        async with client() as http:
            response = await bounded_request(http, config.get("method", "GET").upper(), url, message="规则响应超过 8 MB",
                params=config.get("query"), headers={**self.headers, **config.get("headers", {})},
                **({"data": config.get("body")} if body_type == "form" else {"json": config.get("body")}))
            return response

    async def search(self, keyword):
        rule = self.rule
        if rule.get("searchMode") == "api":
            config = rule["searchApiConfig"]
            data = (await self.request(config["request"], {"keyword": keyword})).json()
            return [{"title": str(first(row, config["namePath"])), "source": str(first(row, config["sourcePath"])),
                "poster": str(first(row, config.get("imagePath", "")))} for row in values(data, config["listPath"])]
        url = rule["searchURL"].replace("@keyword", quote(keyword))
        request = {"url": url}
        if rule.get("usePost"):
            parts = urlsplit(url)
            request = {"url": urlunsplit(parts._replace(query="")), "method": "POST", "bodyType": "form", "body": {"searchword": keyword}}
        response = await self.request(request, {})
        tree = html.fromstring(response.text)
        results = []
        for node in tree.xpath(rule["searchList"]):
            names = node.xpath("." + rule["searchName"] if rule["searchName"].startswith("//") else rule["searchName"])
            links = node.xpath("." + rule["searchResult"] if rule["searchResult"].startswith("//") else rule["searchResult"])
            if not names or not links:
                continue
            name = names[0].text_content().strip() if hasattr(names[0], "text_content") else str(names[0])
            link = links[0].get("href") if hasattr(links[0], "get") else str(links[0])
            pictures = []
            # Lazy-load attributes contain the cover; src is often a shared placeholder.
            for attribute in ("data-original", "data-src", "data-lazy-src", "src"):
                pictures = [value.strip() for value in node.xpath(f".//img/@{attribute}") if value.strip()]
                if pictures:
                    break
            if link:
                results.append({"title": name, "source": urljoin(str(response.url), link), "poster": urljoin(str(response.url), pictures[0]) if pictures else ""})
        return results

    async def chapters(self, source):
        rule, results = self.rule, []
        if rule.get("chapterMode") == "api":
            config = rule["chapterApiConfig"]
            data = (await self.request(config["request"], {"source": source})).json()
            context = {"source": source, **{key: first(data, path) for key, path in config.get("variables", {}).items()}}
            for road_index, road in enumerate(values(data, config["roadsPath"])):
                episodes = []
                for index, episode in enumerate(values(road, config["episodesPath"])):
                    url = first(episode, config.get("episodeUrlPath", ""))
                    if not url:
                        template = substitute(config.get("episodePage", {}), {**context, "roadIndex": road_index, "roadNumber": road_index + 1, "episodeIndex": index, "episodeNumber": index + 1})
                        url = template.get("url", "")
                        if template.get("query"):
                            url += ("&" if "?" in url else "?") + urlencode(template["query"])
                    episodes.append({"title": str(first(episode, config["episodeNamePath"])), "url": urljoin(self.base, url), "number": index + 1})
                results.append({"name": str(first(road, config.get("roadNamePath", ""), f"线路 {road_index + 1}")), "episodes": episodes})
        else:
            response = await self.request({"url": source}, {})
            tree = html.fromstring(response.text)
            for index, road in enumerate(tree.xpath(rule["chapterRoads"])):
                expression = rule["chapterResult"]
                nodes = road.xpath("." + expression if expression.startswith("//") else expression)
                episodes = [{"title": node.text_content().strip(), "url": urljoin(str(response.url), node.get("href", "")), "number": i + 1} for i, node in enumerate(nodes) if hasattr(node, "get") and node.get("href")]
                if episodes:
                    results.append({"name": f"线路 {index + 1}", "episodes": episodes})
        for road in results:
            for episode in road["episodes"]:
                episode["parsed"] = parse_name(episode["title"])
        return results

    async def resolve(self, url):
        return await resolve_media(url, self.headers)


def resource_provider(document):
    if document.get("provider") == "maccms":
        from .vod import MacCMSProvider
        return MacCMSProvider(document)
    return KazumiProvider(document)


def player_media_url(text):
    """Read MacCMS's selected player URL without executing page JavaScript."""
    for match in re.finditer(r"\b(?:var|let|const)\s+player_\w+\s*=\s*", text):
        try:
            player, _ = json.JSONDecoder().raw_decode(text[match.end():])
            if not isinstance(player, dict) or player.get("flag") != "play":
                continue
            url = player.get("url")
            if not isinstance(url, str) or len(url) > 16384:
                continue
            encoding = str(player.get("encrypt", 0))
            if encoding == "2":
                url = unquote(base64.b64decode(url, validate=True).decode("utf-8"))
            elif encoding == "1":
                url = unquote(url)
            elif encoding != "0":
                continue
            http_url(url)
            if re.search(r"\.(?:m3u8|mp4|mkv|webm)$", urlsplit(url).path, re.I):
                return url
        except (ValueError, UnicodeError, binascii.Error):
            continue
    return None


async def resolve_media(url, headers=None, depth=0):
    http_url(url)
    headers = headers or {}
    if re.search(r"\.(?:m3u8|mp4|mkv|webm)(?:\?|$)", url, re.I):
        return {"url": url, "headers": headers, "type": "hls" if ".m3u8" in url.lower() else "http"}
    async with client() as http:
        response = await bounded_request(http, "GET", url, headers=headers, message="播放页超过 8 MB")
        selected_url = player_media_url(response.text)
        if selected_url:
            return await resolve_media(selected_url, {**headers, "Referer": str(response.url)}, depth + 1)
        text = html_entities.unescape(response.text).replace("\\/", "/")
        # A page can contain ad/poster MP4 URLs. Only player source assignments
        # count as evidence; arbitrary media strings are not the selected episode.
        match = re.search(r'''(?:["']?\b(?:url|file|src)["']?\s*[:=]\s*["'])(https?://[^\s"'<>\\]+\.(?:m3u8|mp4)(?:\?[^\s"'<>\\]*)?)''', text, re.I)
        if match:
            return await resolve_media(match[1], {**headers, "Referer": str(response.url)}, depth + 1)
        if depth < 2:
            tree = html.fromstring(text)
            for link in tree.xpath("//video/@src | //source/@src | //iframe/@src")[:3]:
                try:
                    return await resolve_media(urljoin(str(response.url), link), {**headers, "Referer": str(response.url)}, depth + 1)
                except Exception:
                    continue
    if not settings().resolver_url:
        raise ValueError("该资源需要网页解析，请启用 Compose browser 配置并设置解析服务地址")
    async with client(internal=True) as http:
        try:
            response = await http.post(settings().resolver_url.rstrip("/") + "/resolve", json={"url": url, "headers": headers},
                headers={"Authorization": "Bearer " + settings().resolver_token}, timeout=70)
        except httpx.TimeoutException:
            raise ValueError("网页解析超时，请重试或更换线路") from None
        except httpx.RequestError:
            raise ValueError("无法连接网页解析服务，请检查解析容器是否运行") from None
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.is_error:
            detail = payload.get("detail") if isinstance(payload, dict) else None
            if response.status_code in {401, 403}:
                message = "解析服务认证失败，请检查主服务与解析服务的共享密钥"
            elif response.status_code == 422 and isinstance(detail, list):
                # Validation details can include the submitted cookies/headers.
                message = "解析接口不兼容，请同步更新主服务与解析服务"
            elif isinstance(detail, str) and detail.strip():
                message = detail.strip()[:500]
            else:
                message = f"解析服务异常（HTTP {response.status_code}），请检查解析容器日志"
            raise ValueError(message)
        if not isinstance(payload, dict) or not isinstance(payload.get("url"), str):
            raise ValueError("解析服务没有返回有效的媒体地址")
        http_url(payload["url"])
        return payload


async def refresh_feed(feed_id):
    with session() as db:
        feed = db.get(Feed, feed_id)
        if not feed:
            raise ValueError("RSS 源不存在")
        url = feed.url
    async with client() as http:
        response = await bounded_request(http, "GET", url, message="RSS 内容超过 8 MB")
        document = feedparser.parse(response.content)
        if document.bozo and not document.entries:
            raise ValueError("RSS 格式无法解析")
    added = 0
    with session() as db:
        for row in document.entries:
            uri = next((e.get("href") for e in row.get("enclosures", []) if e.get("href")), None)
            if not uri:
                links = [row.get("link", ""), *[item.get("href", "") for item in row.get("links", [])]]
                uri = next((u for u in links if u.startswith("magnet:") or ".torrent" in u), None)
            if not uri:
                continue
            key = resource_key(uri)
            if not db.scalar(select(Resource).where(Resource.key == key)):
                db.add(Resource(key=key, feed_id=feed_id, title=row.get("title", "未命名资源"), uri=uri,
                    published=row.get("published", ""), parsed=parse_name(row.get("title", ""))))
                db.flush()
                added += 1
            from .models import FeedEntry
            resource = db.scalar(select(Resource).where(Resource.key == key))
            if not db.scalar(select(FeedEntry).where(FeedEntry.feed_id == feed_id, FeedEntry.resource_id == resource.id)):
                db.add(FeedEntry(feed_id=feed_id, resource_id=resource.id))
        feed = db.get(Feed, feed_id)
        feed.last_checked, feed.error = now(), ""
    from .rss import process_feed
    await process_feed(feed_id)
    return {"added": added}


