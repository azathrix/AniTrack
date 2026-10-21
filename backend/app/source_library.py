"""Explicit links between a website title and a library work; never title matching."""
import asyncio
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select

from .db import get_setting, session, set_setting
from .models import Library, Rule, Setting, Work, now
from .identities import bangumi_seasons, find_identity, grouping_matches
from .providers import PROVIDERS, save_metadata
from .resources import resource_provider
from .schemas import WebsiteInput


def source_key(rule_id, source):
    parts = urlsplit(source)
    # Apple CMS detail query parameters and CDN tokens can change independently
    # of the site's title ID. The rule remains part of the identity.
    identity = parse_qs(parts.query).get("ids", [""])[0]
    return rule_id, (parts.netloc, parts.path.rstrip("/"), identity) if identity else source


def source_bindings(db):
    works = {w.id: w for w in db.scalars(select(Work))}
    result = {}
    for setting in db.scalars(select(Setting).where(Setting.key.startswith("website_bindings:"))):
        work = works.get(setting.key.removeprefix("website_bindings:"))
        if not work:
            continue
        for binding in setting.value.values():
            if binding.get("rule_id") and binding.get("source"):
                result[source_key(binding["rule_id"], binding["source"])] = {
                    "work_id": work.id, "library_id": binding.get("library_id") or work.library_id,
                    "target_season": binding.get("season", 1), "work_kind": work.kind,
                }
    return result


def prepare_collection(data):
    with session() as db:
        rule = db.get(Rule, data.rule_id)
        library = db.get(Library, data.library_id)
        if not rule or not rule.enabled:
            raise ValueError("来源不存在或已停用")
        if not library or library.kind != data.kind:
            raise ValueError("请选择类型匹配的媒体库")
        if data.work_id:
            work = db.get(Work, data.work_id)
            if not work or not work.confirmed or work.kind != data.kind:
                raise ValueError("请选择已匹配且类型相同的作品")
        elif not data.external_id:
            raise ValueError("请先匹配作品")
        work_id = data.work_id
        if not work_id:
            identity = find_identity(db, data.provider, data.external_id, data.kind)
            existing = db.get(Work, identity.work_id) if identity else None
            if existing:
                if not existing.confirmed or existing.kind != data.kind:
                    raise ValueError("作品已变化，请重新匹配")
                work_id = existing.id
        linked = source_bindings(db).get(source_key(rule.id, data.source))
        if linked and linked["work_id"] != work_id:
            raise ValueError("此来源已录入其他作品，请从该作品详情修改匹配")
        if work_id and data.provider == "bangumi" and data.kind == "tv" and data.external_id:
            season = next((n for n, value in bangumi_seasons(db, work_id).items() if value == data.external_id), None)
            if season is not None and season != data.season:
                raise ValueError(f"该 Bangumi 条目对应第 {season} 季，请修正目标季")
        needs_metadata = not work_id or (data.provider == "bangumi" and data.kind == "tv" and data.external_id
            and data.external_id not in bangumi_seasons(db, work_id).values())
        return rule.document, work_id, needs_metadata


async def collect_source(data):
    document, work_id, needs_metadata = await asyncio.to_thread(prepare_collection, data)
    requests = [asyncio.create_task(resource_provider(document).chapters(data.source))]
    if needs_metadata:
        requests.append(asyncio.create_task(PROVIDERS[data.provider]().detail(data.external_id, data.kind)))
    try:
        results = await asyncio.gather(*requests)
    finally:
        # A failed source must not leave the other request running after the
        # dialog reports failure. No work is saved until both reads succeed.
        for request in requests:
            if not request.done():
                request.cancel()
        await asyncio.gather(*requests, return_exceptions=True)
    roads, detail = results[0], results[1] if len(results) > 1 else None
    if data.road >= len(roads):
        raise ValueError("请选择有效的线路")
    if detail and detail["kind"] != data.kind:
        raise ValueError("匹配结果与入库类型不同")
    return await asyncio.to_thread(save_collection, data, work_id, roads, detail)


def save_collection(data, prepared_work_id, roads, detail):
    with session(immediate=True) as db:
        library, rule = db.get(Library, data.library_id), db.get(Rule, data.rule_id)
        if not library or library.kind != data.kind or not rule or not rule.enabled:
            raise ValueError("媒体库或来源已变化，请重新选择")
        work_id = data.work_id or prepared_work_id
        # Duplicate confirmations and different sites for one external identity
        # reuse the existing work without overwriting its manual metadata edits.
        if not work_id:
            identity = find_identity(db, data.provider, data.external_id, data.kind)
            work_id = identity.work_id if identity else None
            if not work_id and detail and grouping_matches(db, detail):
                raise ValueError("发现已录入的关联作品，请选择所属作品和目标季")
        work = db.get(Work, work_id) if work_id else None
        if work_id and (not work or work.kind != data.kind or not work.confirmed):
            raise ValueError("作品已变化，请重新匹配")
        linked = source_bindings(db).get(source_key(rule.id, data.source))
        if linked and linked["work_id"] != work_id:
            raise ValueError("此来源已录入其他作品，请从该作品详情修改匹配")
        if not work:
            work = save_metadata(db, detail, library_id=library.id, target_season=data.season)
            set_setting(db, "metadata_refresh:" + work.id, {"checked_at": now(), "updated_at": now(), "error": ""})
        elif detail and data.provider == "bangumi" and data.kind == "tv":
            save_metadata(db, detail, work.id, target_season=data.season)
        if not work.library_id:
            work.library_id = library.id
        key = "website_bindings:" + work.id
        saved = get_setting(db, key)
        season = data.season if work.kind == "tv" else 1
        previous = saved.get(str(season), {})
        if source_key(previous.get("rule_id"), previous.get("source", "")) != source_key(rule.id, data.source):
            previous = {}
        binding = WebsiteInput(work_id=work.id, library_id=library.id, season=season, rule_id=rule.id, source=data.source,
            road=data.road, road_name=roads[data.road]["name"], episode_offset=previous.get("episode_offset", 0),
            mappings=previous.get("mappings", {})).model_dump()
        set_setting(db, key, {**saved, str(binding["season"]): binding})
        return work.id
