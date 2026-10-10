"""Isolated, single-browser resolver. No host volumes or published ports."""
import asyncio
import hmac
import ipaddress
import os
import socket
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException
from playwright.async_api import async_playwright
from pydantic import BaseModel, Field

app = FastAPI(title="AniTrack resolver")
semaphore = asyncio.Semaphore(1)


class ResolveInput(BaseModel):
    url: str
    headers: dict[str, str] = Field(default_factory=dict)


async def public_address(url):
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
        return False
    try:
        entries = await asyncio.get_running_loop().getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        return bool(entries) and all(ipaddress.ip_address(row[4][0]).is_global for row in entries)
    except (OSError, ValueError):
        return False


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/resolve")
async def resolve(data: ResolveInput, authorization: str = Header(default="")):
    token = os.getenv("RESOLVER_TOKEN", "")
    if len(token) < 32:
        raise HTTPException(503, "请配置至少 32 位 RESOLVER_TOKEN")
    if not hmac.compare_digest(authorization, "Bearer " + token):
        raise HTTPException(401, "身份校验失败")
    if not await public_address(data.url):
        raise HTTPException(400, "解析来源必须是公开 HTTP(S) 地址")
    async with semaphore, async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, channel=os.getenv("RESOLVER_BROWSER_CHANNEL") or None,
            args=["--disable-dev-shm-usage"])
        try:
            safe_headers = {k: v for k, v in data.headers.items() if k.lower() in {"referer", "user-agent", "origin"}}
            context = await browser.new_context(extra_http_headers=safe_headers, accept_downloads=False, service_workers="block")
            cookie = next((v for k, v in data.headers.items() if k.lower() == "cookie"), "")
            # Cookies only belong to the source host, never every embedded third-party request.
            if cookie:
                from http.cookies import SimpleCookie
                parsed_cookies = SimpleCookie()
                parsed_cookies.load(cookie)
                await context.add_cookies([{"name": name, "value": value.value, "url": data.url}
                                           for name, value in parsed_cookies.items()])
            found = asyncio.get_running_loop().create_future()
            async def intercept(route):
                if not await public_address(route.request.url):
                    await route.abort()
                    return
                await route.continue_()
            await context.route("**/*", intercept)
            page = await context.new_page()
            async def response_received(response):
                content_type = response.headers.get("content-type", "").lower()
                url = response.url
                media_type = "hls" if ".m3u8" in urlsplit(url).path.lower() or "mpegurl" in content_type else "http" if content_type.startswith("video/") else None
                if media_type and response.status < 400 and not found.done():
                    headers = await response.request.all_headers()
                    headers = {k: v for k, v in headers.items() if k.lower() in {"referer", "origin", "user-agent", "cookie"}}
                    found.set_result({"url": url, "type": media_type, "headers": headers})
            page.on("response", response_received)
            await page.goto(data.url, wait_until="domcontentloaded", timeout=30000)
            await page.evaluate("document.querySelectorAll('video').forEach(v => { v.muted = true; v.play().catch(() => {}); })")
            try:
                return await asyncio.wait_for(found, timeout=25)
            except TimeoutError:
                raise HTTPException(422, "未找到可下载的媒体地址；来源可能需要交互或已失效")
        finally:
            await browser.close()
