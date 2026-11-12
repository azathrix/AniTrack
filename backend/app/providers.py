import asyncio
import hashlib
import time
from datetime import date
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Protocol

import httpx
from sqlalchemy import delete, select

from .db import get_setting, session, set_setting
from .media import bind_identity
from .identities import bangumi_bindings, bind_season_identity
from .season_metadata import reconcile_subject, regular_episodes
from .models import Episode, ExternalIdentity, Season, Work
from .network import client, provider_config

force_refresh = ContextVar("metadata_force_refresh", default=False)
request_clients = ContextVar("metadata_request_clients", default=None)


@asynccontextmanager
async def metadata_requests():
    # Share connections only within this detail request. A fully cached detail
    # opens no client, and separate requests/event loops never share a pool.
    clients = []
    token = request_clients.set(clients)
    try:
        yield
    finally:
        request_clients.reset(token)
        for http in clients:
            await http.aclose()


async def gather_metadata(*requests):
    tasks = [asyncio.create_task(request) for request in requests]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class MetadataProvider(Protocol):
    async def search(self, query: str, kind: str) -> list[dict]: ...
    async def detail(self, identity: str, kind: str) -> dict: ...


def read_metadata_cache(key):
    with session() as db:
        return get_setting(db, key)


def write_metadata_cache(key, data):
    # Reserve the writer before reading the cache row: parallel seasons can
    # finish together, and download progress uses the same SQLite database.
    with session(immediate=True) as db:
        set_setting(db, key, {"expires": time.time() + 3600, "data": data})


async def cached_request(url, *, method="GET", params=None, body=None, headers=None):
    key = "cache:" + hashlib.sha256(repr((url, method, params, body)).encode()).hexdigest()
    cached = await asyncio.to_thread(read_metadata_cache, key)
    if not force_refresh.get() and cached.get("expires", 0) > time.time():
        return cached["data"]
    clients = request_clients.get()
    if clients is None:
        async with client() as http:
            response = await http.request(method, url, params=params, json=body, headers=headers)
    else:
        if not clients:
            clients.append(client())
        response = await clients[0].request(method, url, params=params, json=body, headers=headers)
    response.raise_for_status()
    data = response.json()
    await asyncio.to_thread(write_metadata_cache, key, data)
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

    async def popular(self, kind, page=1):
        data = await self.request(f"/{kind}/popular", page=page)
        return {"items": [self.normalize(row, kind) for row in data.get("results", [])],
                "has_more": page < min(int(data.get("total_pages") or 1), 100)}

    async def detail(self, identity, kind="tv"):
        async with metadata_requests():
            return await self._detail(identity, kind)

    async def _detail(self, identity, kind):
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
            seasons = await gather_metadata(*(fetch_season(s) for s in data.get("seasons", [])))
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
        async with metadata_requests():
            return await self._detail(identity, kind)

    async def related(self, identity):
        try:
            related = await self.request(f"/v0/subjects/{identity}/subjects")
            return {"related": [{"provider": "bangumi", "external_id": str(item["id"]),
                "title": item.get("name_cn") or item.get("name", ""), "relation": item.get("relation", "关联"),
                "poster": (item.get("images") or {}).get("common", "")} for item in related if item.get("type") == 2]}
        except httpx.HTTPError:
            return {"related_warning": "关联作品暂时无法获取"}

    async def _detail(self, identity, kind):
        if not str(identity).isdigit():
            raise ValueError("Bangumi ID 应为数字")
        data = await self.request(f"/v0/subjects/{identity}")
        result = self.normalize(data)
        result["episode_count"] = data.get("eps") or 0
        result["kind"] = kind
        result["external_ids"] = {"bangumi": str(identity)}
        result["seasons"], result["episodes"] = [], []
        # Bangumi's subject/episode structure is preserved separately, never silently treated as TMDB season 1.
        async def fetch_episodes():
            episodes, offset = [], 0
            while True:
                page = await self.request("/v0/episodes", params={"subject_id": identity, "limit": 100, "offset": offset})
                episodes.extend(page.get("data", []))
                offset += len(page.get("data", []))
                if not page.get("data") or offset >= page.get("total", offset):
                    return episodes

        episodes, related = await gather_metadata(fetch_episodes(), self.related(identity))
        result["source_episodes"] = [{"id": str(e["id"]), "number": e.get("sort"), "type": e.get("type"),
            "title": e.get("name_cn") or e.get("name"), "air_date": e.get("airdate")} for e in episodes]
        result.update(related)
        return result


PROVIDERS = {"tmdb": TMDB, "bangumi": Bangumi}


def save_metadata(db, data: dict, work_id=None, library_id=None, *, refresh=False, target_season=None,
        binding_mode="replace", replace_subject=None, episode_offset=None):
    work = db.get(Work, work_id) if work_id else None
    new_work = work is None
    if work_id and not work:
        raise ValueError("作品不存在")
    if work and work.kind != data["kind"]:
        raise ValueError("剧集与电影不能合并；请从整理页面为文件重新选择对应类型的作品")
    if refresh and work:
        active = metadata_source(db, work.id).get("provider")
        season_refresh = data.get("provider") == "bangumi" and target_season is not None and str(
            data.get("external_id") or data.get("external_ids", {}).get("bangumi")) in {key for key, part in bangumi_bindings(db, work.id).items() if part["season"] == target_season}
        if active and data.get("provider") and data["provider"] != active and not season_refresh:
            return work
    new_tmdb = data.get("external_ids", {}).get("tmdb")
    if work and new_tmdb:
        current = db.scalar(select(ExternalIdentity).where(ExternalIdentity.work_id == work.id,
            ExternalIdentity.provider == "tmdb", ExternalIdentity.scope == "work"))
        if current and current.external_id != str(new_tmdb):
            # Replace the structure of the incorrectly identified work, keeping human file/mapping decisions.
            db.execute(delete(Episode).where(Episode.work_id == work.id))
            db.execute(delete(Season).where(Season.work_id == work.id))
            db.execute(delete(ExternalIdentity).where(ExternalIdentity.work_id == work.id, ExternalIdentity.scope == "season"))
            db.execute(delete(ExternalIdentity).where(ExternalIdentity.work_id == work.id, ExternalIdentity.provider == "bangumi"))
            set_setting(db, "source_episodes:" + work.id + ":bangumi", {})
            set_setting(db, "airing:" + work.id, {})
            work.related = []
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
    if not policy and not new_work:
        policy = metadata_source(db, work.id)
    provider = data.get("provider") or next(iter(data.get("external_ids", {})), "")
    season_subject = provider == "bangumi" and work.kind == "tv"
    update_work = not season_subject or new_work or not work.confirmed
    if provider == "bangumi" and work.kind == "tv":
        subject_id = str(data.get("external_id") or data.get("external_ids", {}).get("bangumi", ""))
        known_bindings = bangumi_bindings(db, work.id)
        existing_season = known_bindings.get(subject_id, {}).get("season")
        season_number = target_season if target_season is not None else existing_season
        if season_number is None:
            if not new_work and work.confirmed:
                raise ValueError("请指定该 Bangumi 条目对应的季度")
            season_number = 1
        if type(season_number) is not int or not 0 <= season_number <= 999:
            raise ValueError("目标季不正确")
        if existing_season is not None and existing_season != season_number:
            raise ValueError("该 Bangumi 条目已绑定其他季，请先修正原有对应关系")
        if policy.get("provider") == "bangumi" and policy.get("season", 1) == season_number and (
                not policy.get("external_id") or policy["external_id"] in {subject_id, replace_subject} or
                (binding_mode == "replace" and len([p for p in known_bindings.values() if p["season"] == season_number]) == 1)):
            update_work = True
        episode_offset, parts = reconcile_subject(db, work, season_number, {**data, "external_id": subject_id},
            mode=binding_mode, replace_subject=replace_subject, episode_offset=episode_offset)
        data = {**data, "seasons": [{"number": season_number, "title": data["title"], "poster": data.get("poster", ""),
            "external_ids": {"bangumi": subject_id}}], "episodes": []}
        for item in data.get("source_episodes", []):
            number = item.get("number")
            # Specials from different subjects all start at 1; never merge them into S00 implicitly.
            if item.get("type") != 0 or not isinstance(number, (int, float)) or number <= 0 or not float(number).is_integer():
                continue
            aired = item.get("air_date")
            try:
                aired = date.fromisoformat(aired).isoformat() if aired else None
            except (ValueError, TypeError):
                aired = None
            data["episodes"].append({"season": season_number, "number": int(number) + episode_offset,
                "title": item.get("title", ""), "air_date": aired, "external_ids": {"bangumi": str(item["id"])}})
        if update_work:
            policy = {**policy, "season": season_number, "external_id": subject_id}
    if provider and update_work:
        policy = {**policy, "provider": provider}
        set_setting(db, "metadata_source:" + work.id, policy)
    if provider:
        from .airing import store_airing
        tmdb_season = db.scalar(select(Season).where(Season.work_id == work.id, Season.number == season_number)) if season_subject else None
        if not season_subject or not (tmdb_season and tmdb_season.external_ids.get("tmdb")):
            airing_data = data
            if season_subject:
                episodes = [{**e, "number": n} for part in parts for n, e in
                    regular_episodes(part.get("episodes", []), part.get("episode_offset", 0)).items()]
                total = sum(p.get("episode_count", 0) for p in parts) if all(p.get("episode_count") for p in parts) else 0
                airing_data = {**data, "source_episodes": episodes, "episode_count": total}
            store_airing(db, work.id, airing_data, season_number if season_subject else 1)
    for field in ["title", "original_title", "year", "overview", "poster", "backdrop", "rating", "genres", "related"]:
        if update_work and field not in policy.get("locked_fields", []) and field in data and (data[field] not in (None, "", []) or field == "related"):
            setattr(work, field, data[field])
    if library_id:
        work.library_id = library_id
    work.confirmed = True
    if "source_episodes" in data and not season_subject:
        set_setting(db, "source_episodes:" + work.id + ":bangumi", {"episodes": data["source_episodes"]})
    for provider, identity in data.get("external_ids", {}).items():
        if not (season_subject and provider == "bangumi"):
            bind_identity(db, work, provider, identity)
    # Load each collection once, then retain existing IDs and fields while
    # applying metadata. Per-episode SELECTs also force an INSERT flush each time.
    seasons = {item.number: item for item in db.scalars(select(Season).where(Season.work_id == work.id))} if data.get("seasons") else {}
    episodes = {(item.season, item.number): item for item in db.scalars(select(Episode).where(Episode.work_id == work.id))} if data.get("episodes") else {}
    for values in data.get("seasons", []):
        season = seasons.get(values["number"])
        if not season:
            season = Season(work_id=work.id, number=values["number"])
            db.add(season)
            db.flush()
            seasons[values["number"]] = season
        for key in ["title", "poster"]:
            if values.get(key) and not (season_subject and (season.external_ids.get("tmdb") or season.external_ids.get("bangumi") != subject_id)):
                setattr(season, key, values[key])
        for source, identity in values.get("external_ids", {}).items():
            if season_subject and source == "bangumi":
                continue
            previous = season.external_ids.get(source)
            if previous and str(previous) != str(identity):
                for episode in db.scalars(select(Episode).where(Episode.work_id == work.id, Episode.season == season.number)):
                    episode.external_ids = {k: v for k, v in episode.external_ids.items() if k != source}
            bind_season_identity(db, work, season, source, identity)
    for values in data.get("episodes", []):
        episode = episodes.get((values["season"], values["number"]))
        if not episode:
            episode = Episode(work_id=work.id, season=values["season"], number=values["number"])
            db.add(episode)
            episodes[(values["season"], values["number"])] = episode
        for key in ["title", "overview", "air_date", "external_ids"]:
            if key in values:
                if key == "external_ids":
                    episode.external_ids = {**(episode.external_ids or {}), **values[key]}
                elif not (season_subject and (episode.external_ids or {}).get("tmdb")):
                    setattr(episode, key, values[key])
        episode.source_info = {k: v for k, v in (episode.source_info or {}).items() if k != "metadata_retired"}
        if season_subject:
            episode.source_info = {**(episode.source_info or {}), "bangumi_subject": subject_id}
        if values.get("air_date") and episode.source_info:
            episode.source_info = {**episode.source_info, "provisional": False}
    return work


def metadata_source(db, work_id):
    policy = get_setting(db, "metadata_source:" + work_id)
    if policy.get("provider"):
        return policy
    ids = {i.provider for i in db.scalars(select(ExternalIdentity).where(ExternalIdentity.work_id == work_id,
        (ExternalIdentity.scope == "work") | (ExternalIdentity.provider == "bangumi")))}
    # Legacy libraries used TMDB for seasons. Keep that choice rather than silently switching.
    return {**policy, "provider": "tmdb" if "tmdb" in ids else "bangumi" if "bangumi" in ids else "", "season": 1}
