"""Single-admin watch history, independent of expiring playback URLs."""
import hashlib
import json
import math
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert

from .db import session
from .models import MediaFile, PlaybackSession, WatchProgress, Work, now, uid
from .security import require_admin

router = APIRouter(prefix="/api/v1/playback", dependencies=[Depends(require_admin)])


class WatchSource(BaseModel):
    rule_id: str = Field(max_length=64)
    source: str = Field(max_length=4096)
    rule_name: str = Field(default="", max_length=300)
    title: str = Field(default="", max_length=500)


class WatchSelection(BaseModel):
    mode: Literal["local", "website"]
    source: WatchSource | None = None
    season: int = Field(default=1, ge=0, le=9999)
    road: int = Field(default=0, ge=0, le=9999)
    episodeKey: str = Field(max_length=4096)
    page: int = Field(default=1, ge=1, le=100000)
    work_id: str = Field(default="", max_length=64)
    subject: str = Field(default="", max_length=128)
    title: str = Field(default="", max_length=500)
    poster: str = Field(default="", max_length=4096)
    kind: str = Field(default="", max_length=20)
    episode_title: str = Field(default="", max_length=500)


class ProgressInput(BaseModel):
    context: str = Field(min_length=1, max_length=600)
    media_key: str = Field(min_length=1, max_length=8192)
    position: float = Field(ge=0, le=2678400, allow_inf_nan=False)
    duration: float = Field(gt=0, le=2678400, allow_inf_nan=False)
    completed: bool = False
    selection: WatchSelection
    client_session: str = Field(min_length=1, max_length=64)
    sequence: int = Field(ge=1, le=2147483647)
    session_id: int | None = Field(default=None, ge=1)


class PlayerInput(BaseModel):
    context: str = Field(min_length=1, max_length=600)
    media_key: str = Field(min_length=1, max_length=8192)
    client_session: str = Field(min_length=1, max_length=64)
    expected_session: int | None = Field(default=None, ge=0)


def player_session(db, data):
    # Retrying the start request reuses its generation rather than stealing
    # ownership back from a newer player.
    db.execute(insert(PlaybackSession).values(context=data.context, media_key=data.media_key,
        client_session=data.client_session, closed=False).on_conflict_do_nothing(
            index_elements=[PlaybackSession.context, PlaybackSession.client_session]))
    return db.scalar(select(PlaybackSession).where(PlaybackSession.context == data.context,
        PlaybackSession.client_session == data.client_session))


@router.post("/progress/session")
def start_player(data: PlayerInput):
    with session() as db:
        # A retry whose original request never arrived must not take ownership
        # from a player opened (or a history entry cleared) in the meantime.
        db.execute(update(PlaybackSession).where(PlaybackSession.context == data.context)
            .values(closed=PlaybackSession.closed))
        existing = db.scalar(select(PlaybackSession).where(PlaybackSession.context == data.context,
            PlaybackSession.client_session == data.client_session))
        latest = db.scalar(select(func.max(PlaybackSession.id)).where(PlaybackSession.context == data.context)) or 0
        if not existing and data.expected_session is not None and data.expected_session != latest:
            return {"session_id": None, "accepted": False, "progress": None}
        player = player_session(db, data)
        if player.media_key != data.media_key:
            raise ValueError("播放会话与视频不匹配")
        identity = player.id
        accepted = not player.closed and (not existing or identity == latest)
    return {"session_id": identity, "accepted": accepted, "progress": read_progress(data.context, data.media_key)}


def progress_key(context, media_key):
    return hashlib.sha256(json.dumps([context, media_key], ensure_ascii=False).encode()).hexdigest()


@router.get("/progress/state")
def progress_state(context: str = Query(min_length=1, max_length=600), media_key: str = Query(default="", max_length=8192)):
    with session() as db:
        latest = db.scalar(select(func.max(PlaybackSession.id)).where(PlaybackSession.context == context)) or 0
    return {"generation": latest, "progress": read_progress(context, media_key)}


@router.get("/history")
def history(page: int = Query(default=1, ge=1)):
    # Page works, not individual save events or episodes.
    with session() as db:
        latest = select(WatchProgress.id, func.row_number().over(partition_by=WatchProgress.context,
            order_by=(WatchProgress.updated_at.desc(), WatchProgress.id.desc())).label("rank")).subquery()
        total = db.scalar(select(func.count()).select_from(latest).where(latest.c.rank == 1))
        size = 5
        page = min(page, max(1, math.ceil(total / size)))
        records = list(db.scalars(select(WatchProgress).join(latest, latest.c.id == WatchProgress.id)
            .where(latest.c.rank == 1).order_by(WatchProgress.updated_at.desc(), WatchProgress.id.desc())
            .offset((page - 1) * size).limit(size)))
        work_ids = {r.selection.get("work_id") or r.context.removeprefix("anitrick:watch:") for r in records}
        works = {w.id: w for w in db.scalars(select(Work).where(Work.id.in_(work_ids)))}
        files = {f.id: f for f in db.scalars(select(MediaFile).where(MediaFile.id.in_([r.media_key for r in records])))}
        items = []
        for record in records:
            selection = record.selection
            context_id = record.context.removeprefix("anitrick:watch:")
            work = works.get(selection.get("work_id") or context_id)
            source = selection.get("source") or {}
            media = files.get(record.media_key)
            episode = selection.get("episode_title", "")
            if not episode and media and media.episode is not None:
                episode = f"第 {media.episode} 集"
            items.append({"context": record.context, "work_id": work.id if work else "",
                "subject": selection.get("subject") or (context_id if not work and context_id.isdigit() else ""),
                "title": work.title if work else selection.get("title") or source.get("title") or "未命名作品",
                "poster": work.poster if work else selection.get("poster", ""),
                "season": selection.get("season", 1), "episode_title": episode,
                "kind": work.kind if work else selection.get("kind", ""), "source": "本地" if selection.get("mode") == "local" else source.get("rule_name", ""),
                "position": record.position, "duration": record.duration, "completed": record.completed,
                "updated_at": record.updated_at})
        return {"items": items, "page": page, "page_size": size, "total": total}


class HistoryCleanup(BaseModel):
    contexts: list[str] = Field(default_factory=list, max_length=1000)
    all: bool = False


@router.post("/history/cleanup")
def clear_history(data: HistoryCleanup):
    if data.all == bool(data.contexts):
        raise ValueError("请选择要清除的记录")
    with session() as db:
        statement = delete(WatchProgress)
        if not data.all:
            statement = statement.where(WatchProgress.context.in_(set(data.contexts)))
        removed = db.execute(statement).rowcount
        close = update(PlaybackSession).values(closed=True)
        if not data.all:
            close = close.where(PlaybackSession.context.in_(set(data.contexts)))
        db.execute(close)
        # Advance the generation even when a pending start never reached us.
        # A fresh player can use this receipt; a pre-cleanup retry cannot.
        contexts = set(db.scalars(select(PlaybackSession.context).distinct())) if data.all else set(data.contexts)
        for context in contexts:
            db.add(PlaybackSession(context=context, media_key="", client_session=uid(), closed=True))
    return {"cleared": removed}


@router.get("/progress")
def read_progress(context: str = Query(min_length=1, max_length=600), media_key: str = Query(default="", max_length=8192)):
    with session() as db:
        query = select(WatchProgress).where(WatchProgress.context == context)
        if media_key:
            query = query.where(WatchProgress.key == progress_key(context, media_key))
        item = db.scalar(query.order_by(WatchProgress.updated_at.desc()).limit(1))
        if not item:
            return None
        return {name: getattr(item, name) for name in
                ["media_key", "position", "duration", "completed", "selection", "updated_at"]}


@router.post("/progress")
def save_progress(data: ProgressInput):
    if data.position > data.duration + 2:
        raise ValueError("播放进度超过视频时长")
    values = data.model_dump(exclude={"session_id"})
    values["position"] = min(data.position, data.duration)
    values["updated_at"] = now()
    with session() as db:
        if data.session_id is None:
            # Old clients may finish an existing legacy session, but cannot
            # take ownership from a player opened with the new protocol.
            db.execute(update(PlaybackSession).where(PlaybackSession.context == data.context)
                .values(closed=PlaybackSession.closed))
            player = db.scalar(select(PlaybackSession).where(PlaybackSession.context == data.context,
                PlaybackSession.client_session == data.client_session))
            if not player:
                if db.scalar(select(PlaybackSession.id).where(PlaybackSession.context == data.context).limit(1)):
                    return {"ok": True, "accepted": False}
                player = player_session(db, data)
        else:
            # Serialize ownership checks with new-session creation and cleanup.
            # SQLite's deferred SELECT alone would allow a new player to start
            # between this check and the progress write.
            db.execute(update(PlaybackSession).where(PlaybackSession.id == data.session_id)
                .values(closed=PlaybackSession.closed))
            player = db.get(PlaybackSession, data.session_id)
        latest = db.scalar(select(func.max(PlaybackSession.id)).where(PlaybackSession.context == data.context))
        if (not player or player.closed or player.id != latest or player.context != data.context
                or player.media_key != data.media_key or player.client_session != data.client_session):
            return {"ok": True, "accepted": False}
        statement = insert(WatchProgress).values(id=uid(), created_at=now(),
            key=progress_key(data.context, data.media_key), **values)
        # A delayed request from the same player cannot undo a newer seek or end event.
        result = db.execute(statement.on_conflict_do_update(index_elements=[WatchProgress.key], set_=values,
            where=or_(WatchProgress.client_session != data.client_session, WatchProgress.sequence < data.sequence)))
    return {"ok": True, "accepted": bool(result.rowcount)}
