from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import JSON, Boolean, Float, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def uid() -> str:
    return uuid4().hex


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Base(DeclarativeBase):
    pass


class Record(Base):
    __abstract__ = True
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=uid)
    created_at: Mapped[str] = mapped_column(default=now)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)


class Admin(Record):
    __tablename__ = "admins"
    username: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]


class Session(Record):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(unique=True)
    expires_at: Mapped[str]


class Library(Record):
    __tablename__ = "libraries"
    name: Mapped[str]
    path: Mapped[str] = mapped_column(unique=True)
    kind: Mapped[str] = mapped_column(default="tv")
    auto_organize: Mapped[bool] = mapped_column(Boolean, default=False)
    scan_minutes: Mapped[int] = mapped_column(default=60)
    last_scan: Mapped[str | None]


class Work(Record):
    __tablename__ = "works"
    title: Mapped[str]
    original_title: Mapped[str] = mapped_column(default="")
    kind: Mapped[str] = mapped_column(default="tv")
    year: Mapped[int | None]
    overview: Mapped[str] = mapped_column(Text, default="")
    poster: Mapped[str] = mapped_column(default="")
    backdrop: Mapped[str] = mapped_column(default="")
    rating: Mapped[float | None]
    genres: Mapped[list] = mapped_column(JSON, default=list)
    related: Mapped[list] = mapped_column(JSON, default=list)
    confirmed: Mapped[bool] = mapped_column(default=False)
    library_id: Mapped[str | None] = mapped_column(ForeignKey("libraries.id"))


class ExternalIdentity(Record):
    __tablename__ = "external_identities"
    __table_args__ = (UniqueConstraint("provider", "kind", "scope", "external_id"),)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    provider: Mapped[str]
    kind: Mapped[str]
    scope: Mapped[str] = mapped_column(default="work")
    external_id: Mapped[str]


class Season(Record):
    __tablename__ = "seasons"
    __table_args__ = (UniqueConstraint("work_id", "number"),)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    number: Mapped[int]
    title: Mapped[str] = mapped_column(default="")
    poster: Mapped[str] = mapped_column(default="")
    external_ids: Mapped[dict] = mapped_column(JSON, default=dict)


class Episode(Record):
    __tablename__ = "episodes"
    __table_args__ = (UniqueConstraint("work_id", "season", "number"),)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"), index=True)
    season: Mapped[int]
    number: Mapped[int]
    title: Mapped[str] = mapped_column(default="")
    air_date: Mapped[str | None]
    overview: Mapped[str] = mapped_column(Text, default="")
    external_ids: Mapped[dict] = mapped_column(JSON, default=dict)
    source_info: Mapped[dict] = mapped_column(JSON, default=dict)


class EpisodeMapping(Record):
    __tablename__ = "episode_mappings"
    __table_args__ = (UniqueConstraint("work_id", "source", "source_episode"),)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"))
    source: Mapped[str]
    source_episode: Mapped[str]
    season: Mapped[int]
    episode: Mapped[int]


class MediaFile(Record):
    __tablename__ = "media_files"
    path: Mapped[str] = mapped_column(unique=True)
    library_id: Mapped[str] = mapped_column(ForeignKey("libraries.id"))
    work_id: Mapped[str | None] = mapped_column(ForeignKey("works.id"), index=True)
    season: Mapped[int | None]
    episode: Mapped[int | None]
    episode_end: Mapped[int | None]
    size: Mapped[int] = mapped_column(default=0)
    mtime: Mapped[float] = mapped_column(Float, default=0)
    parsed: Mapped[dict] = mapped_column(JSON, default=dict)
    media_info: Mapped[dict] = mapped_column(JSON, default=dict)
    state: Mapped[str] = mapped_column(default="unmatched")
    error: Mapped[str] = mapped_column(default="")


class Downloader(Record):
    __tablename__ = "downloaders"
    name: Mapped[str]
    kind: Mapped[str]
    url: Mapped[str]
    credentials: Mapped[str] = mapped_column(Text, default="")
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(default=True)


class DownloadTask(Record):
    __tablename__ = "download_tasks"
    downloader_id: Mapped[str | None] = mapped_column(ForeignKey("downloaders.id"))
    remote_id: Mapped[str] = mapped_column(default="")
    resource_key: Mapped[str] = mapped_column(unique=True)
    episode_key: Mapped[str | None] = mapped_column(unique=True)
    work_id: Mapped[str | None] = mapped_column(ForeignKey("works.id"))
    library_id: Mapped[str | None] = mapped_column(ForeignKey("libraries.id"))
    season: Mapped[int | None]
    episode: Mapped[int | None]
    title: Mapped[str]
    uri: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(default="queued")
    progress: Mapped[float] = mapped_column(default=0)
    speed: Mapped[int] = mapped_column(default=0)
    eta: Mapped[int | None]
    error: Mapped[str] = mapped_column(default="")
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    cleaned_at: Mapped[str | None]


class Feed(Record):
    __tablename__ = "feeds"
    name: Mapped[str]
    url: Mapped[str] = mapped_column(unique=True)
    enabled: Mapped[bool] = mapped_column(default=True)
    last_checked: Mapped[str | None]
    error: Mapped[str] = mapped_column(default="")


class Resource(Record):
    __tablename__ = "resources"
    key: Mapped[str] = mapped_column(unique=True)
    feed_id: Mapped[str | None] = mapped_column(ForeignKey("feeds.id"))
    title: Mapped[str]
    uri: Mapped[str] = mapped_column(Text)
    published: Mapped[str] = mapped_column(default="")
    parsed: Mapped[dict] = mapped_column(JSON, default=dict)


class FeedEntry(Record):
    __tablename__ = "feed_entries"
    __table_args__ = (UniqueConstraint("feed_id", "resource_id"),)
    feed_id: Mapped[str] = mapped_column(ForeignKey("feeds.id"))
    resource_id: Mapped[str] = mapped_column(ForeignKey("resources.id"))
    state: Mapped[str] = mapped_column(default="pending")
    error: Mapped[str] = mapped_column(default="")
    work_id: Mapped[str | None] = mapped_column(ForeignKey("works.id"))
    season: Mapped[int | None]
    episode: Mapped[int | None]
    task_id: Mapped[str | None] = mapped_column(ForeignKey("download_tasks.id"))


class Subscription(Record):
    __tablename__ = "subscriptions"
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"))
    downloader_id: Mapped[str | None] = mapped_column(ForeignKey("downloaders.id"))
    library_id: Mapped[str] = mapped_column(ForeignKey("libraries.id"))
    season: Mapped[int] = mapped_column(default=1)
    enabled: Mapped[bool] = mapped_column(default=True)
    filters: Mapped[dict] = mapped_column(JSON, default=dict)
    interval_minutes: Mapped[int] = mapped_column(default=30)
    last_checked: Mapped[str | None]
    last_result: Mapped[str] = mapped_column(default="等待首次检查")
    kind: Mapped[str] = mapped_column(default="rss")
    binding: Mapped[dict] = mapped_column(JSON, default=dict)
    baseline: Mapped[int | None]
    schedule_kind: Mapped[str] = mapped_column(default="interval")
    timezone: Mapped[str] = mapped_column(default="Asia/Hong_Kong")
    next_check: Mapped[str | None]


class TorrentPreview(Record):
    __tablename__ = "torrent_previews"
    uri: Mapped[str] = mapped_column(Text)
    name: Mapped[str]
    files: Mapped[list] = mapped_column(JSON)
    expires_at: Mapped[str]
    task_id: Mapped[str | None] = mapped_column(ForeignKey("download_tasks.id"))


class Rule(Record):
    __tablename__ = "rules"
    name: Mapped[str] = mapped_column(unique=True)
    document: Mapped[dict] = mapped_column(JSON)
    source_url: Mapped[str] = mapped_column(default="")
    enabled: Mapped[bool] = mapped_column(default=True)
    error: Mapped[str] = mapped_column(default="")


class OrganizationPlan(Record):
    __tablename__ = "organization_plans"
    state: Mapped[str] = mapped_column(default="preview")
    entries: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str] = mapped_column(default="")


class Job(Record):
    __tablename__ = "jobs"
    kind: Mapped[str]
    state: Mapped[str] = mapped_column(default="queued", index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    progress: Mapped[float] = mapped_column(default=0)
    message: Mapped[str] = mapped_column(default="等待执行")
    attempts: Mapped[int] = mapped_column(default=0)
    updated_at: Mapped[str] = mapped_column(default=now)


class PlaybackSession(Base):
    __tablename__ = "playback_sessions"
    __table_args__ = (UniqueConstraint("context", "client_session"), {"sqlite_autoincrement": True})
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    context: Mapped[str] = mapped_column(index=True)
    media_key: Mapped[str]
    client_session: Mapped[str]
    closed: Mapped[bool] = mapped_column(default=False)


class WatchProgress(Record):
    __tablename__ = "watch_progress"
    key: Mapped[str] = mapped_column(unique=True)
    context: Mapped[str] = mapped_column(index=True)
    media_key: Mapped[str]
    position: Mapped[float] = mapped_column(Float)
    duration: Mapped[float] = mapped_column(Float)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    selection: Mapped[dict] = mapped_column(JSON)
    client_session: Mapped[str]
    sequence: Mapped[int]
    updated_at: Mapped[str] = mapped_column(default=now, index=True)

