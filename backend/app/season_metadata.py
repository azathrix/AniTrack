"""Reconcile a Bangumi subject without discarding other parts or local records."""
from sqlalchemy import delete, select

from .db import get_setting, set_setting
from .identities import bangumi_bindings, bind_season_identity
from .models import DownloadTask, Episode, EpisodeMapping, ExternalIdentity, MediaFile, Season, WatchProgress


def regular_episodes(episodes, offset=0):
    return {int(e["number"]) + offset: e for e in episodes if e.get("type") == 0
        and isinstance(e.get("number"), (int, float)) and e["number"] > 0 and float(e["number"]).is_integer()}


def reconcile_subject(db, work, number, data, *, mode, replace_subject, episode_offset):
    identity = str(data["external_id"])
    bindings = bangumi_bindings(db, work.id)
    current = bindings.get(identity)
    if current and current["season"] != number:
        raise ValueError("该 Bangumi 条目已绑定其他季，请先修正原有对应关系")
    if mode not in {"add", "replace"}:
        raise ValueError("绑定方式不正确")
    parts = {key: value for key, value in bindings.items() if value["season"] == number}
    replaced = str(replace_subject) if replace_subject else None
    if replaced and replaced not in parts:
        raise ValueError("待替换的季度条目已变化，请重新选择")
    if replaced and current and replaced != identity:
        raise ValueError("新条目已经绑定，请选择尚未绑定的条目")
    if not current and mode == "replace" and not replaced and parts:
        if len(parts) != 1:
            raise ValueError("本季有多个条目，请选择要替换的条目")
        replaced = next(iter(parts))
    old = current or parts.get(replaced, {})
    offset = old.get("episode_offset", 0) if episode_offset is None else episode_offset
    if type(offset) is not int or not -9999 <= offset <= 9999:
        raise ValueError("集数偏移不正确")
    incoming = regular_episodes(data.get("source_episodes", []), offset)
    if any(n <= 0 or n > 100000 for n in incoming):
        raise ValueError("偏移后的集号必须为正整数且不超过 100000")
    others = {key: value for key, value in parts.items() if key not in {identity, replaced}}
    for part in others.values():
        if incoming.keys() & regular_episodes(part.get("episodes", []), part.get("episode_offset", 0)).keys():
            raise ValueError("集数范围与本季已绑定条目重叠，请调整集数偏移")

    season = db.scalar(select(Season).where(Season.work_id == work.id, Season.number == number))
    if not season:
        season = Season(work_id=work.id, number=number)
        db.add(season)
        db.flush()
    # Validate ownership before retiring the old binding.
    bind_season_identity(db, work, season, "bangumi", identity, append=True)
    old_episode_ids = {str(e["id"]) for e in old.get("episodes", [])}
    remaining_ids = {str(e["id"]) for e in incoming.values()}
    old_identity = old.get("external_id")
    for episode in db.scalars(select(Episode).where(Episode.work_id == work.id, Episode.season == number)):
        source = episode.external_ids.get("bangumi")
        owned = source and old_identity and (str(source) in old_episode_ids or episode.source_info.get("bangumi_subject") == old_identity
            or (old_identity and not old_episode_ids and len(parts) == 1))
        if source and episode.number in incoming and not owned and str(source) != str(incoming[episode.number]["id"]):
            raise ValueError("集数范围与本季已有分集重叠，请调整集数偏移")
        if not owned:
            continue
        if episode.number in incoming and str(source) in remaining_ids:
            continue
        episode.external_ids = {k: v for k, v in episode.external_ids.items() if k != "bangumi"}
        episode.source_info = {k: v for k, v in episode.source_info.items() if k != "bangumi_subject"}
        if episode.number not in incoming and not episode.external_ids:
            if protected_episode(db, episode):
                episode.source_info = {**episode.source_info, "metadata_retired": True}
            else:
                db.delete(episode)
    if replaced and replaced != identity:
        db.execute(delete(ExternalIdentity).where(ExternalIdentity.work_id == work.id,
            ExternalIdentity.provider == "bangumi", ExternalIdentity.external_id == replaced))
    if not season.external_ids.get("bangumi") or season.external_ids.get("bangumi") == replaced:
        season.external_ids = {**season.external_ids, "bangumi": identity}
    part = {"external_id": identity, "season": number, "episode_offset": offset, "title": data.get("title", ""),
        "episodes": data.get("source_episodes", []), "episode_count": data.get("episode_count", 0),
        "related": data["related"] if "related" in data else (old.get("related", []) if old_identity == identity else [])}
    parts = {**others, identity: part}
    primary = parts.get(season.external_ids["bangumi"], part)
    key = "source_episodes:" + work.id + ":bangumi"
    saved = get_setting(db, key)
    set_setting(db, key, {**saved, "subjects": {**saved.get("subjects", {}), str(number):
        {**primary, "parts": list(parts.values())}}})
    return offset, list(parts.values())


def protected_episode(db, episode):
    for model in (MediaFile, DownloadTask, EpisodeMapping):
        query = select(model.id).where(model.work_id == episode.work_id, model.season == episode.season)
        if model is MediaFile:
            query = query.where(model.episode <= episode.number,
                (model.episode_end >= episode.number) | ((model.episode_end.is_(None)) & (model.episode == episode.number)))
        else:
            query = query.where(model.episode == episode.number)
        if db.scalar(query):
            return True
    # Website history may use opaque source episode keys; preserve its season conservatively.
    return bool(db.scalar(select(WatchProgress.id).where(
        WatchProgress.selection["work_id"].as_string() == episode.work_id,
        WatchProgress.selection["season"].as_integer() == episode.season)))
