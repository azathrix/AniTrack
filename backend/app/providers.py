import asyncio
import hashlib
import time
from datetime import date
from contextvars import ContextVar
from typing import Protocol

import httpx
from sqlalchemy import delete, select

from .db import get_setting, session, set_setting
from .media import bind_identity
from .models import Episode, ExternalIdentity, Season, Work
from .network import client, provider_config

force_refresh = ContextVar("metadata_force_refresh", default=False)


class MetadataProvider(Protocol):
    async def search(self, query: str, kind: str) -> list[dict]: ...
    async def detail(self, identity: str, kind: str) -> dict: ...


async def cached_request(url, *, method="GET", params=None, body=None, headers=None):
    key = "cache:" + hashlib.sha256(repr((url, method, params, body)).encode()).hexdigest()
    with session() as db:
        cached = get_setting(db, key)
        if not force_refresh.get() and cached.get("expires", 0) > time.time():
            return cached["data"]
    async with client() as http:
        response = await http.request(method, url, params=params, json=body, headers=headers)
        response.raise_for_status()
        data = response.json()
    with session() as db:
        set_setting(db, key, {"expires": time.time() + 3600, "data": data})
    return data


class TMDB:
    async def request(self, path, **params):
        token = provider_config().get("tmdb_token")
        if not token:
            raise ValueError("请先在设置中填写 TMDB API Read Access Token")
        return await cached_request("https://api.themoviedb.org/3" + path,
            params={"language": "zh-CN", **params}, headers={"Authorization": f"Bearer {token}"})

    @staticmethod
    def normalize(data, kind):
        date = data.get("release_date") or data.get("first_air_date") or ""
        return {"provider": "tmdb", "external_id": str(data["id"]), "kind": kind,
            "title": data.get("title") or data.get("name"), "original_title": data.get("original_title") or data.get("original_name", ""),
            "year": int(date[:4]) if date else None, "overview": data.get("overview", ""),
            "poster": "https://image.tmdb.org/t/p/w500" + data["poster_path"] if data.get("poster_path") else "",
            "backdrop": "https://image.tmdb.org/t/p/w1280" + data["backdrop_path"] if data.get("backdrop_path") else "",
            "rating": data.get("vote_average"), "genres": [g["name"] for g in data.get("genres", [])]}

    async def search(self, query, kind="tv"):
        data = await self.request(f"/search/{kind}", query=query)
        return [self.normalize(row, kind) for row in data.get("results", [])]

    async def detail(self, identity, kind="tv"):
        if not str(identity).isdigit() or kind not in {"tv", "movie"}:
            raise ValueError("TMDB ID 或媒体类型不正确")
        data = await self.request(f"/{kind}/{identity}", append_to_response="external_ids")
        result = self.normalize(data, kind)
        result["airing_status"] = data.get("status")
        result["external_ids"] = {"tmdb": str(identity)}
        for provider in ["imdb", "tvdb"]:
            value = data.get("external_ids", {}).get(f"{provider}_id")
            if value:
                result["external_ids"][provider] = str(value)
        result["seasons"], result["episodes"] = [], []
        if kind == "tv":
            semaphore = asyncio.Semaphore(3)
            async def fetch_season(season):
                async with semaphore:
                    return await self.request(f"/tv/{identity}/season/{season['season_number']}")
            seasons = await asyncio.gather(*(fetch_season(s) for s in data.get("seasons", [])))
            for season in seasons:
                result["seasons"].append({"number": season["season_number"], "title": season.get("name", ""),
                    "external_ids": {"tmdb": str(season["id"])}, "poster": "https://image.tmdb.org/t/p/w500" + season["poster_path"] if season.get("poster_path") else ""})
                result["episodes"].extend({"season": e["season_number"], "number": e["episode_number"],
                    "title": e.get("name", ""), "air_date": e.get("air_date"), "overview": e.get("overview", ""),
                    "external_ids": {"tmdb": str(e["id"])}} for e in season.get("episodes", []))
        return result


class Bangumi:
    async def request(self, path, method="GET", body=None, params=None):
        token = provider_config().get("bangumi_token")
        return await cached_request("https://api.bgm.tv" + path, method=method, body=body, params=params,
            headers={"Authorization": f"Bearer {token}"} if token else {})

    @staticmethod
    def normalize(row):
        start = row.get("date") or row.get("air_date", "")
        return {"provider": "bangumi", "external_id": str(row["id"]), "kind": "tv",
            "title": row.get("name_cn") or row.get("name"), "original_title": row.get("name", ""),
            "year": int(start[:4]) if start and start[:4].isdigit() else None,
            "overview": row.get("summary", ""), "poster": (row.get("images") or {}).get("large") or (row.get("images") or {}).get("common", ""),
            "backdrop": "", "rating": (row.get("rating") or {}).get("score"), "genres": []}

    async def search(self, query, kind="tv"):
        data = await self.request("/v0/search/subjects", "POST", {"keyword": query, "sort": "match", "filter": {"type": [2]}}, {"limit": 24})
        return [self.normalize(row) for row in data.get("data", [])]

    async def discover(self, mode="trending", day=0, offset=0, tag="", query=""):
        if mode == "calendar" and not query:
            data = await self.request("/calendar")
            return [dict(self.normalize(row), weekday=group["weekday"]["id"]) for group in data
                if not day or group["weekday"]["id"] == day for row in group.get("items", [])]
        filters = {"type": [2]}
        if tag:
            filters["tag"] = [tag]
        data = await self.request("/v0/search/subjects", "POST", {"keyword": query, "sort": "match" if query else "heat", "filter": filters}, {"limit": 24, "offset": offset})
        return [self.normalize(row) for row in data.get("data", [])]

    async def detail(self, identity, kind="tv"):
        if not str(identity).isdigit():
            raise ValueError("Bangumi ID 应为数字")
        data = await self.request(f"/v0/subjects/{identity}")
        result = self.normalize(data)
        result["episode_count"] = data.get("eps") or 0
        result["kind"] = kind
        result["external_ids"] = {"bangumi": str(identity)}
        result["seasons"], result["episodes"] = [], []
        # Bangumi's subject/episode structure is preserved separately, never silently treated as TMDB season 1.
        episodes, offset = [], 0
        while True:
            page = await self.request("/v0/episodes", params={"subject_id": identity, "limit": 100, "offset": offset})
            episodes.extend(page.get("data", []))
            offset += len(page.get("data", []))
            if not page.get("data") or offset >= page.get("total", offset):
                break
        result["source_episodes"] = [{"id": str(e["id"]), "number": e.get("sort"), "type": e.get("type"),
            "title": e.get("name_cn") or e.get("name"), "air_date": e.get("airdate")} for e in episodes]
        try:
            related = await self.request(f"/v0/subjects/{identity}/subjects")
            result["related"] = [{"provider": "bangumi", "external_id": str(item["id"]),
                "title": item.get("name_cn") or item.get("name", ""), "relation": item.get("relation", "关联"),
                "poster": (item.get("images") or {}).get("common", "")} for item in related if item.get("type") == 2]
        except httpx.HTTPError:
            result["related_warning"] = "关联作品暂时无法获取"
        return result


PROVIDERS = {"tmdb": TMDB, "bangumi": Bangumi}


def save_metadata(db, data: dict, work_id=None, library_id=None, *, refresh=False, target_season=None):
    work = db.get(Work, work_id) if work_id else None
    if work_id and not work:
        raise ValueError("作品不存在")
    if work and work.kind != data["kind"]:
        raise ValueError("剧集与电影不能合并；请从整理页面为文件重新选择对应类型的作品")
    if refresh and work:
        active = metadata_source(db, work.id).get("provider")
        if active and data.get("provider") and data["provider"] != active:
            return work
    new_tmdb = data.get("external_ids", {}).get("tmdb")
    if work and new_tmdb:
        current = db.scalar(select(ExternalIdentity).where(ExternalIdentity.work_id == work.id,
            ExternalIdentity.provider == "tmdb", ExternalIdentity.scope == "work"))
        if current and current.external_id != str(new_tmdb):
            # Replace the structure of the incorrectly identified work, keeping human file/mapping decisions.
            db.execute(delete(Episode).where(Episode.work_id == work.id))
            db.execute(delete(Season).where(Season.work_id == work.id))
    if not work:
        work = Work(title=data["title"], kind=data["kind"], library_id=library_id)
        db.add(work)
        db.flush()
    policy = get_setting(db, "metadata_source:" + work.id)
    fields = ["title", "original_title", "year", "overview", "poster", "backdrop", "rating", "genres", "related"]
    if refresh and not policy:
        # Legacy rows have no edit history; do not guess which existing text was hand edited.
        policy = {**metadata_source(db, work.id), "legacy_protected": True,
            "locked_fields": [field for field in fields if getattr(work, field) not in (None, "", [])]}
    elif not refresh and policy.get("legacy_protected"):
        policy = {**policy, "legacy_protected": False, "locked_fields": []}
    provider = data.get("provider") or next(iter(data.get("external_ids", {})), "")
    if refresh and policy.get("provider") and provider != policy["provider"]:
        return work
    if provider == "bangumi" and work.kind == "tv":
        season_number = target_season if target_season is not None else policy.get("season", 1)
        if not isinstance(season_number, int) or not 0 <= season_number <= 999:
            raise ValueError("目标季不正确")
        data = {**data, "seasons": [{"number": season_number, "title": data["title"], "poster": data.get("poster", ""),
            "external_ids": {"bangumi": str(data.get("external_id", data.get("external_ids", {}).get("bangumi", "")))}}], "episodes": []}
        for item in data.get("source_episodes", []):
            number = item.get("number")
            if item.get("type") not in {0, 1} or not isinstance(number, (int, float)) or number <= 0 or not float(number).is_integer():
                continue
            aired = item.get("air_date")
            try:
                aired = date.fromisoformat(aired).isoformat() if aired else None
            except (ValueError, TypeError):
                aired = None
            data["episodes"].append({"season": season_number if item.get("type") == 0 else 0, "number": int(number),
                "title": item.get("title", ""), "air_date": aired, "external_ids": {"bangumi": str(item["id"])}})
        policy = {**policy, "season": season_number}
    if provider:
        policy = {**policy, "provider": provider}
        set_setting(db, "metadata_source:" + work.id, policy)
        from .airing import store_airing
        store_airing(db, work.id, data, policy.get("season", 1))
    for field in ["title", "original_title", "year", "overview", "poster", "backdrop", "rating", "genres", "related"]:
        if field not in policy.get("locked_fields", []) and field in data and data[field] not in (None, "", []):
            setattr(work, field, data[field])
    if library_id:
        work.library_id = library_id
    work.confirmed = True
    if "source_episodes" in data:
        set_setting(db, "source_episodes:" + work.id + ":bangumi", {"episodes": data["source_episodes"]})
    for provider, identity in data.get("external_ids", {}).items():
        bind_identity(db, work, provider, identity)
    for values in data.get("seasons", []):
        season = db.scalar(select(Season).where(Season.work_id == work.id, Season.number == values["number"]))
        if not season:
            season = Season(work_id=work.id, number=values["number"])
            db.add(season)
        for key in ["title", "poster", "external_ids"]:
            setattr(season, key, values.get(key, {} if key == "external_ids" else ""))
    for values in data.get("episodes", []):
        episode = db.scalar(select(Episode).where(Episode.work_id == work.id, Episode.season == values["season"], Episode.number == values["number"]))
        if not episode:
            episode = Episode(work_id=work.id, season=values["season"], number=values["number"])
            db.add(episode)
        for key in ["title", "overview", "air_date", "external_ids"]:
            if key in values:
                setattr(episode, key, values[key])
        if values.get("air_date") and episode.source_info:
            episode.source_info = {**episode.source_info, "provisional": False}
    return work


def metadata_source(db, work_id):
    policy = get_setting(db, "metadata_source:" + work_id)
    if policy.get("provider"):
        return policy
    ids = {i.provider for i in db.scalars(select(ExternalIdentity).where(ExternalIdentity.work_id == work_id,
        ExternalIdentity.scope == "work"))}
    # Legacy libraries used TMDB for seasons. Keep that choice rather than silently switching.
    return {**policy, "provider": "tmdb" if "tmdb" in ids else "bangumi" if "bangumi" in ids else "", "season": 1}
