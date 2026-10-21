"""Work identities and season identities have different scopes."""
from sqlalchemy import select

from .models import ExternalIdentity, Season, Setting, Work


SERIES_RELATIONS = {"前传", "续集"}


def find_identity(db, provider, external_id, kind):
    scopes = ["work", "season"] if provider == "bangumi" and kind == "tv" else ["work"]
    return db.scalar(select(ExternalIdentity).where(ExternalIdentity.provider == provider,
        ExternalIdentity.kind == kind, ExternalIdentity.scope.in_(scopes),
        ExternalIdentity.external_id == str(external_id)))


def bangumi_seasons(db, work_id):
    return {s.number: str(s.external_ids["bangumi"]) for s in db.scalars(select(Season).where(
        Season.work_id == work_id)) if s.external_ids.get("bangumi")}


def bind_season_identity(db, work, season, provider, external_id):
    identity = str(external_id)
    if not identity.isdigit():
        raise ValueError(f"{provider} 季度 ID 应为数字")
    # Older versions already wrote season JSON, without a scoped identity row.
    other = db.scalar(select(Season).where(Season.external_ids[provider].as_string() == identity,
        Season.id != season.id))
    if other:
        raise ValueError("该季度 ID 已绑定其他季，请先修正原有对应关系")
    existing = db.scalar(select(ExternalIdentity).where(ExternalIdentity.provider == provider,
        ExternalIdentity.kind == work.kind, ExternalIdentity.scope == "season", ExternalIdentity.external_id == identity))
    legacy = db.scalar(select(ExternalIdentity).where(ExternalIdentity.provider == provider,
        ExternalIdentity.kind == work.kind, ExternalIdentity.scope == "work", ExternalIdentity.external_id == identity)) if provider == "bangumi" else None
    if (existing and existing.work_id != work.id) or (legacy and legacy.work_id != work.id):
        raise ValueError("该外部 ID 已绑定另一作品，请先修正原有绑定")
    previous = (season.external_ids or {}).get(provider)
    if previous and str(previous) != identity:
        for old in db.scalars(select(ExternalIdentity).where(ExternalIdentity.work_id == work.id,
                ExternalIdentity.provider == provider, ExternalIdentity.scope.in_(["work", "season"] if provider == "bangumi" else ["season"]),
                ExternalIdentity.external_id == str(previous))):
            db.delete(old)
    if not existing:
        if legacy:
            legacy.scope = "season"
        else:
            db.add(ExternalIdentity(work_id=work.id, provider=provider, kind=work.kind, scope="season", external_id=identity))
    elif legacy and legacy.scope == "work":
        db.delete(legacy)
    season.external_ids = {**(season.external_ids or {}), provider: identity}


def series_index(db):
    works = {w.id: {"work_id": w.id, "title": w.title, "ids": {}, "related": list(w.related)}
        for w in db.scalars(select(Work).where(Work.kind == "tv", Work.confirmed.is_(True)))}
    for identity in db.scalars(select(ExternalIdentity).where(ExternalIdentity.provider == "bangumi", ExternalIdentity.kind == "tv")):
        if identity.work_id in works:
            works[identity.work_id]["ids"][identity.external_id] = None
    for season in db.scalars(select(Season).where(Season.work_id.in_(works))):
        if season.external_ids.get("bangumi"):
            works[season.work_id]["ids"][str(season.external_ids["bangumi"])] = season.number
    for setting in db.scalars(select(Setting).where(Setting.key.startswith("source_episodes:"), Setting.key.endswith(":bangumi"))):
        work = works.get(setting.key.removeprefix("source_episodes:").removesuffix(":bangumi"))
        if work:
            for subject in setting.value.get("subjects", {}).values():
                if subject.get("external_id") in work["ids"]:
                    work["related"].extend(subject.get("related", []))
    return list(works.values())


def grouping_matches(db, data, index=None):
    """Only provider IDs and explicit sequel/prequel edges count as evidence."""
    provider, kind = data.get("provider"), data.get("kind", "tv")
    identity = str(data.get("external_id") or data.get("external_ids", {}).get(provider, ""))
    if provider != "bangumi" or kind != "tv":
        exact = find_identity(db, provider, identity, kind)
        if exact:
            work = db.get(Work, exact.work_id)
            return [{"work_id": work.id, "title": work.title, "season": None, "exact": True, "reason": "相同来源 ID"}]
        return []
    index = series_index(db) if index is None else index
    exact = [{"work_id": w["work_id"], "title": w["title"], "season": w["ids"][identity], "exact": True,
        "reason": "相同来源 ID"} for w in index if identity in w["ids"]]
    if exact:
        return exact
    related = {str(r["external_id"]): r.get("relation") for r in data.get("related", [])
        if r.get("provider") == "bangumi" and r.get("relation") in SERIES_RELATIONS}
    matches = {}
    for work in index:
        series_ids = set(work["ids"]) | {str(r["external_id"]) for r in work["related"]
            if r.get("provider") == "bangumi" and r.get("relation") in SERIES_RELATIONS}
        # A shared, explicitly related season also connects S1 -> S2 <- S3,
        # even when S2 has not yet been imported locally.
        if series_ids.intersection(related) or identity in series_ids:
            matches[work["work_id"]] = {"work_id": work["work_id"], "title": work["title"], "season": None,
                "exact": False, "reason": "Bangumi 前传 / 续集关联"}
    return list(matches.values())
