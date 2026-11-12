"""Explicit links between a website title and a library work; never title matching."""
import asyncio
import hashlib
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select

from .db import get_setting, session, set_setting
from .models import Library, Rule, Setting, Subscription, Work, now
from .identities import bangumi_bindings, find_identity, grouping_matches
from .providers import PROVIDERS, save_metadata
from .resources import resource_provider
from .schemas import WebsiteInput


def source_key(rule_id, source):
    parts = urlsplit(source)
    # Apple CMS detail query parameters and CDN tokens can change independently
    # of the site's title ID. The rule remains part of the identity.
    identity = parse_qs(parts.query).get("ids", [""])[0]
    return rule_id, (parts.netloc, parts.path.rstrip("/"), identity) if identity else source


def source_binding_key(binding):
    return repr((binding.get("season", 1), source_key(binding.get("rule_id"), binding.get("source", ""))))


def merge_website_sources(saved, legacy):
    # Legacy settings remain the default selection and may have manual edits.
    result = {source_binding_key(item): item for item in saved.values() if item.get("source")}
    result.update({source_binding_key(item): item for item in legacy.values() if item.get("source")})
    return list(result.values())


def website_sources(db, work_id):
    return merge_website_sources(get_setting(db, "website_sources:" + work_id),
        get_setting(db, "website_bindings:" + work_id))


def save_website_source(db, data):
    assert_source_owner(db, data.rule_id, data.source, data.work_id)
    binding = data.model_dump()
    work_id = data.work_id
    sources = website_sources(db, work_id)
    saved = {hashlib.sha256(source_binding_key(item).encode()).hexdigest(): item for item in sources}
    saved[hashlib.sha256(source_binding_key(binding).encode()).hexdigest()] = binding
    set_setting(db, "website_sources:" + work_id, saved)
    key = "website_bindings:" + work_id
    set_setting(db, key, {**get_setting(db, key), str(data.season): binding})


def source_bindings(db):
    works = {w.id: w for w in db.scalars(select(Work))}
    settings = {s.key: s.value for s in db.scalars(select(Setting).where(
        Setting.key.startswith("website_bindings:") | Setting.key.startswith("website_sources:")))}
    result = {}
    for work in works.values():
        for binding in merge_website_sources(settings.get("website_sources:" + work.id, {}),
                settings.get("website_bindings:" + work.id, {})):
            if binding.get("rule_id") and binding.get("source"):
                result.setdefault(source_key(binding["rule_id"], binding["source"]), []).append({
                    "work_id": work.id, "library_id": binding.get("library_id") or work.library_id,
                    "target_season": binding.get("season", 1), "work_kind": work.kind, "work_title": work.title, "binding": binding,
                })
    return {key: binding_result(matches) for key, matches in result.items()}


def update_source_label(db, work_id, data):
    key = source_binding_key(data.model_dump())
    sources = website_sources(db, work_id)
    if not any(source_binding_key(item) == key for item in sources):
        raise ValueError("来源已移除，请刷新后重试")
    def renamed(item):
        return {**item, "label": data.label.strip()} if source_binding_key(item) == key else item
    set_setting(db, "website_sources:" + work_id, {
        hashlib.sha256(source_binding_key(item).encode()).hexdigest(): renamed(item) for item in sources})
    legacy_key = "website_bindings:" + work_id
    set_setting(db, legacy_key, {number: renamed(item) for number, item in get_setting(db, legacy_key).items()})
    for subscription in db.scalars(select(Subscription).where(Subscription.work_id == work_id,
            Subscription.kind == "kazumi", Subscription.season == data.season)):
        if source_key(subscription.binding.get("rule_id"), subscription.binding.get("source", "")) == source_key(data.rule_id, data.source):
            subscription.binding = {**subscription.binding, "label": data.label.strip()}


def binding_result(matches):
    if not matches:
        return None
    # Keep the shared work identity, but never choose a season or owner by row order.
    result = {key: matches[0][key] if len({m[key] for m in matches}) == 1 else None
        for key in ("work_id", "library_id", "target_season", "work_kind", "work_title")}
    return {**result, "binding": matches[0]["binding"] if len(matches) == 1 else None,
        "bindings": matches, "ambiguous": len(matches) > 1}


def source_binding(db, rule_id, source, work_id=None, season=None):
    result = source_bindings(db).get(source_key(rule_id, source))
    return binding_result([item for item in result["bindings"]
        if (not work_id or item["work_id"] == work_id) and (season is None or item["target_season"] == season)]) if result else None


def assert_source_owner(db, rule_id, source, work_id):
    linked = source_bindings(db).get(source_key(rule_id, source))
    other = next((item for item in linked["bindings"] if item["work_id"] != work_id), None) if linked else None
    if other:
        raise ValueError(f"此来源已关联《{other['work_title']}》，请先在该作品的来源管理中移除")


def remove_website_source(db, work_id, data):
    key = source_key(data.rule_id, data.source)
    def matches(item):
        return item.get("season", 1) == data.season and source_key(item.get("rule_id"), item.get("source", "")) == key
    saved = [item for item in website_sources(db, work_id) if not matches(item)]
    set_setting(db, "website_sources:" + work_id, {
        hashlib.sha256(source_binding_key(item).encode()).hexdigest(): item for item in saved})
    legacy = {number: item for number, item in get_setting(db, "website_bindings:" + work_id).items() if not matches(item)}
    for item in saved:
        legacy.setdefault(str(item.get("season", 1)), item)
    set_setting(db, "website_bindings:" + work_id, legacy)
    for subscription in db.scalars(select(Subscription).where(Subscription.work_id == work_id,
            Subscription.kind == "kazumi", Subscription.season == data.season)):
        if source_key(subscription.binding.get("rule_id"), subscription.binding.get("source", "")) == key:
            subscription.enabled, subscription.next_check, subscription.last_result = False, None, "来源已移除"
            status_key = "subscription_completed:" + subscription.id
            set_setting(db, status_key, {**get_setting(db, status_key), "cancelled": True})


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
        assert_source_owner(db, rule.id, data.source, work_id)
        if work_id and data.provider == "bangumi" and data.kind == "tv" and data.external_id:
            season = bangumi_bindings(db, work_id).get(data.external_id, {}).get("season")
            if season is not None and season != data.season:
                raise ValueError(f"该 Bangumi 条目对应第 {season} 季，请修正目标季")
        needs_metadata = not work_id or (data.provider == "bangumi" and data.kind == "tv" and data.external_id
            and (data.external_id not in bangumi_bindings(db, work_id) or (data.episode_offset is not None
                and data.episode_offset != bangumi_bindings(db, work_id).get(data.external_id, {}).get("episode_offset"))))
        if work_id and data.provider == "tmdb" and data.external_id:
            known = find_identity(db, data.provider, data.external_id, data.kind)
            needs_metadata = not known or known.work_id != work_id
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
            matches = grouping_matches(db, detail) if not work_id and detail else []
            if matches and not (data.allow_new and all(m.get("candidate") for m in matches)):
                raise ValueError("发现已录入的关联作品，请选择所属作品和目标季")
        work = db.get(Work, work_id) if work_id else None
        if work_id and (not work or work.kind != data.kind or not work.confirmed):
            raise ValueError("作品已变化，请重新匹配")
        assert_source_owner(db, rule.id, data.source, work_id)
        if not work:
            work = save_metadata(db, detail, library_id=library.id, target_season=data.season, binding_mode="add", episode_offset=data.episode_offset)
            set_setting(db, "metadata_refresh:" + work.id, {"checked_at": now(), "updated_at": now(), "error": ""})
        elif detail:
            save_metadata(db, detail, work.id, target_season=data.season, binding_mode="add", episode_offset=data.episode_offset)
        if not work.library_id:
            work.library_id = library.id
        season = data.season if work.kind == "tv" else 1
        previous = next((item for item in website_sources(db, work.id) if item.get("season", 1) == season
            and source_key(item.get("rule_id"), item.get("source", "")) == source_key(rule.id, data.source)), {})
        metadata_offset = bangumi_bindings(db, work.id).get(data.external_id, {}).get("episode_offset", 0)
        offset = data.source_episode_offset if data.source_episode_offset is not None else previous.get(
            "episode_offset", metadata_offset if data.provider == "bangumi" else 0)
        binding = WebsiteInput(work_id=work.id, library_id=library.id, season=season, rule_id=rule.id, source=data.source,
            road=data.road, road_name=roads[data.road]["name"], episode_offset=offset,
            mappings=previous.get("mappings", {}), label=previous.get("label") or data.source_title)
        save_website_source(db, binding)
        return work.id
