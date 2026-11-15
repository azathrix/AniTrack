"""Bounded recovery for read-only built-in media transfers."""
from asyncio import sleep
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx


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
        retry_after = error.response.headers.get("retry-after", "")
        if retry_after:
            try:
                seconds = int(retry_after) if retry_after.isdecimal() else (
                    parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)).total_seconds()
                # Do not hold a download slot indefinitely or retry before a long server cooldown.
                if seconds > 120:
                    return None
                delay = max(delay, int(seconds) + 1)
            except (ValueError, TypeError, OverflowError):
                pass
    return delay


async def wait_to_retry(delay):
    await sleep(delay)
