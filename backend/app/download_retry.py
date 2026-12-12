"""Bounded recovery for read-only built-in media transfers."""
import time
from asyncio import sleep
from contextvars import ContextVar
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx
from pydantic import BaseModel, Field


connection_limit = ContextVar("connection_limit", default=12)


RETRY_DELAYS = (2, 4, 8, 16)


class IncompleteDownload(ValueError):
    pass


def retry_delay(error, attempt, *, refreshable=False):
    if attempt >= len(RETRY_DELAYS):
        return None
    delay = RETRY_DELAYS[attempt]
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status not in {408, 429, 500, 502, 503, 504} and not (refreshable and status in {401, 403}):
            return None
        seconds = server_delay(error)
        if seconds > 120:
            return None
        delay = max(delay, seconds)
    return delay


async def wait_to_retry(delay):
    await sleep(delay)


class TransferOptions(BaseModel):
    downloads: int = Field(2, ge=1, le=6)
    connections: int = Field(6, ge=1, le=12)
    fragment_retries: int = Field(10, ge=1, le=20)
    connect_timeout: int = Field(15, ge=3, le=120)
    read_timeout: int = Field(60, ge=5, le=300)
    auto_recover: bool = True
    playback_first: bool = True
    cache_mb: int = Field(128, ge=0, le=1024)

    def configure(self, http):
        http.timeout = httpx.Timeout(self.read_timeout, connect=self.connect_timeout)

    def parallelism(self):
        width = min(self.connections, connection_limit.get())
        return min(2, width) if self.playback_first and time.monotonic() < watching_until else width


watching_until = 0.0


def mark_watching():
    global watching_until
    watching_until = time.monotonic() + 40


def options(db=None):
    from .db import get_setting, session
    if db is None:
        with session() as db:
            return options(db)
    return TransferOptions(**get_setting(db, "transfer"))


class RetryLater(Exception):
    def __init__(self, reason, seconds, cooldowns=0):
        super().__init__(reason)
        self.seconds = seconds
        self.cooldowns = cooldowns


TRANSIENT = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError,
             httpx.HTTPStatusError, IncompleteDownload, TimeoutError)


def server_delay(error):
    if not isinstance(error, httpx.HTTPStatusError):
        return 0
    value = error.response.headers.get("retry-after", "")
    if not value:
        return 0
    try:
        return int(value) if value.isdecimal() else max(0, int((
            parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()) + 1)
    except (TypeError, ValueError, OverflowError):
        return 0
