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


def provider_config():
    with session() as db:
        data = get_setting(db, "providers")
        return {**data, **decrypt(data.get("secrets", ""))}

