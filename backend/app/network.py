from urllib.parse import urlsplit
import httpx

from .config import settings
from .db import get_setting, session
from .security import decrypt


def http_url(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("请输入不含账号密码的 HTTP(S) 地址")
    return value


def client(*, internal=False, **kwargs):
    proxy = None
    if not internal:
        with session() as db:
            proxy = get_setting(db, "network").get("proxy") or None
    return httpx.AsyncClient(timeout=30, follow_redirects=True, proxy=proxy,
                             headers={"User-Agent": settings().user_agent}, **kwargs)


async def bounded_request(http, method, url, *, limit=8 * 1024 * 1024, message="响应超过 8 MB", **kwargs):
    """Limit decoded bytes while streaming, including responses without a length."""
    headers = {"Accept-Encoding": "identity", **kwargs.pop("headers", {})}
    async with http.stream(method, url, headers=headers, **kwargs) as response:
        response.raise_for_status()
        length = response.headers.get("content-length", "")
        if response.headers.get("content-encoding", "identity") == "identity" and length.isdecimal() and int(length) > limit:
            raise ValueError(message)
        data = bytearray()
        async for chunk in response.aiter_bytes(64 * 1024):
            if len(data) + len(chunk) > limit:
                raise ValueError(message)
            data.extend(chunk)
        # The body is already decoded; retaining Content-Encoding would decode
        # it twice. Preserve the final request URL and text charset for callers.
        headers = {k: v for k, v in response.headers.items()
                   if k.lower() not in {"content-encoding", "content-length", "transfer-encoding"}}
        return httpx.Response(response.status_code, headers=headers, content=bytes(data), request=response.request)


def provider_config():
    with session() as db:
        data = get_setting(db, "providers")
        return {**data, **decrypt(data.get("secrets", ""))}

