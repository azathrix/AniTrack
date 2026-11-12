"""Work identities and season identities have different scopes."""
import re
import unicodedata

from sqlalchemy import func, select

from .db import get_setting
from .catalog import active_episode

from .models import Episode, ExternalIdentity, Season, Setting, Work


SERIES_RELATIONS = {"前传", "续集"}


def find_identity(db, provider, external_id, kind):
    scopes = ["work", "season"] if provider == "bangumi" and kind == "tv" else ["work"]
    return db.scalar(select(ExternalIdentity).where(ExternalIdentity.provider == provider,
        ExternalIdentity.kind == kind, ExternalIdentity.scope.in_(scopes),
        ExternalIdentity.external_id == str(external_id)))


def subject_parts(subject):
    return subject.get("parts") or ([subject] if subject.get("external_id") else [])


def bangumi_bindings(db, work_id):
    """Read multipart bindings and legacy single-ID seasons without rewriting saves."""
    result = {}
    saved = get_setting(db, "source_episodes:" + work_id + ":bangumi")
    for number, subject in saved.get("subjects", {}).items():
        for part in subject_parts(subject):
            result[str(part["external_id"])] = {**part, "season": int(number),
                "episode_offset": part.get("episode_offset", 0)}
    for season in db.scalars(select(Season).where(Season.work_id == work_id)):
        identity = season.external_ids.get("bangumi")
        if identity:
            result.setdefault(str(identity), {"external_id": str(identity), "season": season.number, "episode_offset": 0})
    return result


def bangumi_seasons(db, work_id):
    return {s.number: str(s.external_ids["bangumi"]) for s in db.scalars(select(Season).where(
        Season.work_id == work_id)) if s.external_ids.get("bangumi")}


def bind_season_identity(db, work, season, provider, external_id, *, append=False):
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
    if provider == "bangumi":
        bound = bangumi_bindings(db, work.id).get(identity)
        if bound and bound["season"] != season.number:
            raise ValueError("该季度 ID 已绑定其他季，请先修正原有对应关系")
        if bound:
            append = True
    previous = (season.external_ids or {}).get(provider)
    if previous and str(previous) != identity and not append:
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
    if not append or not previous:
        season.external_ids = {**(season.external_ids or {}), provider: identity}


def series_index(db):
    works = {w.id: {"work_id": w.id, "title": w.title, "ids": {}, "related": list(w.related),
        "original_title": w.original_title, "year": w.year, "providers": set(), "seasons": []}
        for w in db.scalars(select(Work).where(Work.kind == "tv", Work.confirmed.is_(True)))}
    for identity in db.scalars(select(ExternalIdentity).where(ExternalIdentity.kind == "tv")):
        if identity.work_id in works:
            works[identity.work_id]["providers"].add(identity.provider)
            if identity.provider == "bangumi":
                works[identity.work_id]["ids"][identity.external_id] = None
    for season in db.scalars(select(Season).where(Season.work_id.in_(works))):
        works[season.work_id]["seasons"].append({"number": season.number, "title": season.title})
        if season.external_ids.get("bangumi"):
            works[season.work_id]["ids"][str(season.external_ids["bangumi"])] = season.number
    for setting in db.scalars(select(Setting).where(Setting.key.startswith("source_episodes:"), Setting.key.endswith(":bangumi"))):
        work = works.get(setting.key.removeprefix("source_episodes:").removesuffix(":bangumi"))
        if work:
            for number, subject in setting.value.get("subjects", {}).items():
                for part in subject_parts(subject):
                    work["ids"][str(part["external_id"])] = int(number)
                    work["related"].extend(part.get("related", []))
    summaries = {(wid, number): (count, first_date) for wid, number, count, first_date in db.execute(
        select(Episode.work_id, Episode.season, func.count(), func.min(Episode.air_date)).where(
            Episode.work_id.in_(works), active_episode()).group_by(Episode.work_id, Episode.season))}
    for work in works.values():
        for season in work["seasons"]:
            count, first_date = summaries.get((work["work_id"], season["number"]), (0, None))
            season.update(count=count, year=first_date[:4] if first_date else None)
    return list(works.values())


def grouping_matches(db, data, index=None):
    """Exact IDs, explicit relations, then unconfirmed cross-provider candidates."""
    provider, kind = data.get("provider"), data.get("kind", "tv")
    identity = str(data.get("external_id") or data.get("external_ids", {}).get(provider, ""))
    if provider != "bangumi" or kind != "tv":
        exact = find_identity(db, provider, identity, kind)
        if exact:
            work = db.get(Work, exact.work_id)
            return [{"work_id": work.id, "title": work.title, "season": None, "exact": True, "reason": "相同来源 ID"}]
        if provider != "tmdb" or kind != "tv":
            return []
        return cross_source_candidates(data, series_index(db) if index is None else index)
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
    return list(matches.values()) or cross_source_candidates(data, index)


def normalized_title(value):
    value = unicodedata.normalize("NFKC", value or "").casefold()
    value = re.sub(r"(?:第[0-9一二三四五六七八九十]+[季期]|(?:season|part)\s*\d+|\d+(?:st|nd|rd|th)\s*season|[上下]半部|[上下]篇|\d+期)\s*$", "", value)
    return re.sub(r"[\W_]+", "", value)


def cross_source_candidates(data, index):
    titles = {normalized_title(data.get(key)) for key in ("title", "original_title")} - {""}
    candidates = []
    for work in index:
        names = {normalized_title(work.get(key)) for key in ("title", "original_title")} - {""}
        # A title alone is not enough, and a candidate never marks a work as imported.
        if not titles.intersection(names):
            continue
        season_matches = [s for s in work["seasons"] if data.get("year") and str(data["year"]) == s.get("year")]
        year_matches = bool(data.get("year") and data["year"] == work["year"])
        if not year_matches and not season_matches:
            continue
        count = data.get("episode_count")
        if count and season_matches:
            fitting = [s for s in season_matches if s.get("count") == count]
            if fitting:
                season_matches = fitting
        candidates.append({"work_id": work["work_id"], "title": work["title"], "exact": False,
            "candidate": True, "season": season_matches[0]["number"] if len(season_matches) == 1 else None,
            "reason": "名称及年份相符" + ("，集数相符" if count and any(s.get("count") == count for s in season_matches) else "")})
    return candidates
