from typing import Literal
from pydantic import BaseModel, Field


class LoginInput(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1)


class LibraryInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    path: str
    kind: Literal["tv", "movie"] = "tv"
    auto_organize: bool = False
    scan_minutes: int = Field(default=60, ge=5, le=10080)


class OrganizationCleanupInput(BaseModel):
    ids: list[str] = Field(min_length=1)


class DownloaderInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["qbittorrent", "transmission", "aria2"]
    url: str
    credentials: dict = Field(default_factory=dict)
    options: dict = Field(default_factory=dict)
    enabled: bool = True


class DownloadInput(BaseModel):
    origin: Literal["manual", "resource", "subscription"] = "manual"
    downloader_id: str | None = None
    uri: str = Field(min_length=1)
    title: str = "手动下载"
    work_id: str | None = None
    library_id: str | None = None
    season: int | None = Field(default=None, ge=0)
    episode: int | None = Field(default=None, ge=0)
    episode_end: int | None = Field(default=None, ge=0)
    resource_type: Literal["auto", "http", "hls", "page"] = "auto"
    headers: dict = Field(default_factory=dict)
    selected_files: list[int] = Field(default_factory=list)
    rule_id: str | None = None
    builtin: bool = False


class SubscriptionInput(BaseModel):
    work_id: str
    downloader_id: str | None = None
    library_id: str
    season: int = Field(default=1, ge=0)
    enabled: bool = True
    filters: dict = Field(default_factory=dict)
    interval_minutes: int = Field(default=30, ge=5, le=10080)
    kind: Literal["rss", "kazumi"] = "rss"
    binding: dict = Field(default_factory=dict)
    schedule_kind: Literal["interval", "daily"] = "interval"
    timezone: str = "Asia/Hong_Kong"


class FilePathMappingInput(BaseModel):
    file_ids: list[str] = Field(min_length=1, max_length=2000)


class WebsiteInput(BaseModel):
    work_id: str
    library_id: str
    season: int = Field(ge=0)
    rule_id: str
    source: str
    road: int = Field(default=0, ge=0)
    road_name: str = ""
    episode_offset: int = 0
    mappings: dict[str, int] = Field(default_factory=dict)
    label: str = Field(default="", max_length=100)


class WebsiteSourceDeleteInput(BaseModel):
    rule_id: str
    source: str = Field(min_length=1, max_length=4096)
    season: int = Field(ge=0)


class WebsiteSourceLabelInput(WebsiteSourceDeleteInput):
    label: str = Field(max_length=100)


class SourceCollectInput(BaseModel):
    rule_id: str
    source: str = Field(min_length=1, max_length=4096)
    work_id: str | None = None
    library_id: str
    kind: Literal["tv", "movie"]
    season: int = Field(default=1, ge=0, le=999)
    provider: Literal["tmdb", "bangumi"] = "tmdb"
    external_id: str = ""
    episode_offset: int | None = Field(default=None, ge=-9999, le=9999)
    source_episode_offset: int | None = Field(default=None, ge=-9999, le=9999)
    allow_new: bool = False
    road: int = Field(default=0, ge=0)
    source_title: str = Field(default="", max_length=100)


class DownloadEditInput(BaseModel):
    preview_id: str | None = None
    selected_ids: list[int] | None = None
    downloader_id: str | None = None
    library_id: str | None = None
    title: str = "手动下载"
    uri: str = Field(min_length=1)
    resource_type: Literal["auto", "http", "hls", "page"] = "auto"
    season: int | None = Field(default=None, ge=0)
    episode: int | None = Field(default=None, ge=0)
    episode_end: int | None = Field(default=None, ge=0)


class WorkView(BaseModel):
    id: str
    title: str
    original_title: str = ""
    kind: str
    year: int | None = None
    overview: str = ""
    poster: str = ""
    backdrop: str = ""
    rating: float | None = None
    genres: list[str] = Field(default_factory=list)
    related: list[dict] = Field(default_factory=list)
    confirmed: bool = False
    library_id: str | None = None
    external_ids: dict[str, str] = Field(default_factory=dict)
    file_count: int = 0
    collected: int = 0
    total: int = 0
    missing: int = 0
    subscribed: bool = False


class WorksPage(BaseModel):
    items: list[WorkView]
    page: int
    page_size: int
    total: int
    updating: bool

