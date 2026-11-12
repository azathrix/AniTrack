"""Catalogue statistics in bounded queries, shared by list and detail views."""
from datetime import date

from sqlalchemy import and_, case, func, select

from .models import DownloadTask, Episode, ExternalIdentity, MediaFile, Subscription


def episode_presence():
    return select(MediaFile.id).where(MediaFile.work_id == Episode.work_id, MediaFile.state != "missing",
        MediaFile.season == Episode.season, MediaFile.episode <= Episode.number,
        func.coalesce(func.nullif(MediaFile.episode_end, 0), MediaFile.episode) >= Episode.number).exists()


def episode_downloading():
    return select(DownloadTask.id).where(DownloadTask.work_id == Episode.work_id,
        DownloadTask.season == Episode.season, DownloadTask.episode == Episode.number,
        DownloadTask.state.not_in(["failed", "cancelled", "archived"])).exists()


def active_episode():
    return func.coalesce(Episode.source_info["metadata_retired"].as_boolean(), False).is_(False)


def missing_episode():
    return and_(active_episode(), ~episode_presence(), ~episode_downloading(), Episode.air_date.is_not(None), Episode.air_date != "",
        Episode.air_date <= date.today().isoformat())


def work_views(db, works):
    if not works:
        return []
    ids = [work.id for work in works]
    identities = {}
    for item in db.scalars(select(ExternalIdentity).where(ExternalIdentity.work_id.in_(ids), ExternalIdentity.scope == "work")):
        identities.setdefault(item.work_id, {})[item.provider] = item.external_id
    episodes = {identity: (total, collected, missing) for identity, total, collected, missing in db.execute(
        select(Episode.work_id, func.count(), func.sum(case((episode_presence(), 1), else_=0)),
            func.sum(case((missing_episode(), 1), else_=0)))
        .where(Episode.work_id.in_(ids), active_episode()).group_by(Episode.work_id))}
    files = dict(db.execute(select(MediaFile.work_id, func.count()).where(
        MediaFile.work_id.in_(ids), MediaFile.state != "missing").group_by(MediaFile.work_id)).all())
    subscribed = set(db.scalars(select(Subscription.work_id).where(
        Subscription.work_id.in_(ids), Subscription.enabled.is_(True)).distinct()))
    result = []
    for work in works:
        total, collected, missing = episodes.get(work.id, (0, 0, 0))
        result.append({**{column.name: getattr(work, column.name) for column in work.__table__.columns},
            "external_ids": identities.get(work.id, {}), "total": total, "collected": collected, "missing": missing,
            "file_count": files.get(work.id, 0), "subscribed": work.id in subscribed})
    return result
