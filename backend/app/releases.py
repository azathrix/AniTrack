"""Stable releases only. The download host and asset names are fixed by the application."""
import re

from . import VERSION
from .network import client

REPO = "azathrix/AniTrack"


def release_info(data):
    tag = data.get("tag_name", "")
    if data.get("draft") or data.get("prerelease") or not re.fullmatch(r"v[0-9]+[.][0-9]+[.][0-9]+", tag):
        raise ValueError("没有可用的正式版本")
    version = tag[1:]
    return {"current": VERSION, "latest": version,
            "available": tuple(map(int, version.split("."))) > tuple(map(int, VERSION.split("."))),
            "url": f"https://github.com/{REPO}/releases/tag/{tag}"}


async def latest():
    async with client() as http:
        response = await http.get(f"https://api.github.com/repos/{REPO}/releases/latest", timeout=12)
        if response.status_code == 404:
            raise ValueError("尚未发布正式版本")
        response.raise_for_status()
        return release_info(response.json())
