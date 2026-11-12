import asyncio
import hashlib
import math
import os
import secrets
import sqlite3
import tempfile
import time
from contextlib import asynccontextmanager, nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from argon2.exceptions import VerificationError
from fastapi import APIRouter, Body, Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import case, delete, func, select
from sqlalchemy.exc import IntegrityError

from .config import settings
from .catalog import episode_presence, missing_episode, work_views
from .db import get_setting, init_db, session, set_setting
from .downloaders import adapter, capabilities
from .jobs import background_service, enqueue
from .media import bind_identity, episode_status
from .media_views import file_summaries
from .models import (Admin, DownloadTask, Downloader, Episode, EpisodeMapping, ExternalIdentity, Feed,
                     Job, Library, MediaFile, OrganizationPlan, Resource, Rule, Season, Session, Setting, Subscription, TorrentPreview, Work, now)
from .network import client, http_url
from .organizer import make_plan
from .organization_history import cleanup_history, history_entries
from .paths import checked_path
from .pagination import group_rows, task_page, task_selection
from .playback import router as playback_router
from .providers import Bangumi, PROVIDERS, gather_metadata, metadata_requests, metadata_source, save_metadata
from .identities import find_identity, grouping_matches, series_index
from .resources import resource_provider, validate_rule
from .review import count_pending, file_views
from .rule_catalog import get_catalog, install_document, install_from_catalog, read_json, rule_url
from .rss import router as rss_router
from .schemas import DownloadEditInput, DownloadInput, DownloaderInput, LibraryInput, LoginInput, OrganizationCleanupInput, SourceCollectInput, SubscriptionInput, WebsiteInput, WebsiteSourceDeleteInput, WebsiteSourceLabelInput, WorkView, WorksPage
from .security import decrypt, encrypt, hasher, new_session, require_admin
from .subscriptions import preview_subscription
from .transfers import assert_download_idle, enqueue_download
from .upscale import router as upscale_router
from .watch_progress import router as watch_progress_router


@asynccontextmanager
async def lifespan(app):
    init_db()
    from .cinema import CinemaPages
    app.state.cinema = CinemaPages()
    try:
        async with background_service() if settings().scheduler else nullcontext():
            yield
    finally:
        await app.state.cinema.close()


app = FastAPI(title="AniTrack API", version="0.1.0", lifespan=lifespan)
router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_admin)])
attempts = {}


def row(value, exclude=()):
    return {column.name: getattr(value, column.name) for column in value.__table__.columns if column.name not in exclude}


def apply_episode_mapping(media, values):
    if any(key in values for key in ["season", "episode", "episode_end"]):
        media.parsed = {**media.parsed, "manual_mapping": True}
    for key in ["season", "episode", "episode_end"]:
        if key in values:
            value = int(values[key]) if values[key] is not None else None
            if value is not None and value < 0:
                raise ValueError("季集编号不能为负数")
            setattr(media, key, value)
    if media.episode_end is not None and (media.episode is None or media.episode_end < media.episode):
        raise ValueError("合并文件的结束集号不能小于起始集号")


def get(db, model, identity):
    found = db.get(model, identity)
    if not found:
        raise HTTPException(404, "记录不存在")
    return found


@app.exception_handler(ValueError)
async def invalid(_, error):
    return JSONResponse(status_code=400, content={"detail": str(error)})


@app.exception_handler(IntegrityError)
async def conflict(_, error):
    return JSONResponse(status_code=409, content={"detail": "该记录已存在或被其他数据引用，请刷新后重试"})


@app.exception_handler(httpx.HTTPError)
async def upstream(_, error):
    status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
    return JSONResponse(status_code=502, content={"detail": f"外部服务请求失败{f'（HTTP {status}）' if status else ''}，请检查连接、凭据或网络代理"})


@app.get("/api/health")
def health():
    with session() as db:
        db.scalar(select(func.count()).select_from(Admin))
    return {"status": "ok", "version": "0.1.0"}


@app.get("/api/v1/auth/status")
def auth_status(request: Request):
    with session() as db:
        initialized = bool(db.scalar(select(Admin)))
    try:
        require_admin(request)
        authenticated = True
    except HTTPException:
        authenticated = False
    return {"initialized": initialized, "authenticated": authenticated}


def login_limit(request):
    address = request.client.host if request.client else "unknown"
    recent = [t for t in attempts.get(address, []) if time.monotonic() - t < 60]
    if len(recent) >= 10:
        raise HTTPException(429, "尝试次数过多，请一分钟后重试")
    attempts[address] = [*recent, time.monotonic()]


def session_cookie(response, token):
    response.set_cookie("anitrick_session", token, httponly=True, samesite="strict", secure=settings().secure_cookie, max_age=14 * 86400)


@app.post("/api/v1/auth/setup")
def setup(data: LoginInput, request: Request, response: Response):
    login_limit(request)
    with session() as db:
        if db.scalar(select(Admin)):
            raise HTTPException(409, "管理员已创建")
        db.add(Admin(id="admin", username=data.username, password_hash=hasher.hash(data.password)))
        token = new_session(db)
    session_cookie(response, token)
    return {"ok": True}


@app.post("/api/v1/auth/login")
def login(data: LoginInput, request: Request, response: Response):
    login_limit(request)
    with session() as db:
        admin = db.scalar(select(Admin).where(Admin.username == data.username))
        try:
            if not admin or not hasher.verify(admin.password_hash, data.password):
                raise HTTPException(401, "用户名或密码错误")
        except VerificationError:
            raise HTTPException(401, "用户名或密码错误")
        token = new_session(db)
    session_cookie(response, token)
    return {"ok": True}


@router.post("/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get("anitrick_session", "")
    with session() as db:
        current = db.scalar(select(Session).where(Session.token_hash == hashlib.sha256(token.encode()).hexdigest()))
        if current:
            db.delete(current)
    response.delete_cookie("anitrick_session")
    return {"ok": True}


@router.get("/summary")
def summary():
    with session() as db:
        return {"works": db.scalar(select(func.count()).select_from(Work)),
            "files": db.scalar(select(func.count()).select_from(MediaFile)),
            "pending": count_pending(db),
            "downloads": db.scalar(select(func.count()).select_from(DownloadTask).where(DownloadTask.state.in_(["queued", "downloading"]))),
            "subscriptions": db.scalar(select(func.count()).select_from(Subscription).where(Subscription.enabled.is_(True))),
            "libraries": db.scalar(select(func.count()).select_from(Library))}


@router.get("/libraries")
def libraries():
    with session() as db:
        return [row(item) for item in db.scalars(select(Library).order_by(Library.created_at))]


@router.post("/libraries")
def create_library(data: LibraryInput):
    path = checked_path(data.path, True)
    if not path.is_dir():
        raise ValueError("请选择目录")
    with session() as db:
        for existing in db.scalars(select(Library)):
            other = Path(existing.path)
            if path.is_relative_to(other) or other.is_relative_to(path):
                raise ValueError("媒体库目录不能重叠")
        item = Library(**{**data.model_dump(), "path": str(path)})
        db.add(item)
        db.flush()
        return row(item)


@router.put("/libraries/{identity}")
def update_library(identity: str, data: LibraryInput):
    with session() as db:
        item = get(db, Library, identity)
        if str(checked_path(data.path, True)) != item.path:
            raise ValueError("已有媒体库的根目录不能直接更换，请添加新的媒体库")
        for key in ["name", "auto_organize", "scan_minutes"]:
            setattr(item, key, getattr(data, key))
        return row(item)


@router.post("/libraries/{identity}/scan")
def scan(identity: str):
    with session() as db:
        get(db, Library, identity)
        return row(enqueue(db, "scan", {"library_id": identity}))


@router.get("/paths")
def browse_paths(path: str = ""):
    if not path:
        return {"path": "", "parent": None, "directories": [str(p) for p in settings().roots]}
    target = checked_path(path, True)
    return {"path": str(target), "parent": str(target.parent) if any(target.parent.is_relative_to(root) for root in settings().roots) else "",
            "directories": [str(p) for p in sorted(target.iterdir()) if p.is_dir() and not p.name.startswith(".")]}


@router.post("/paths/check")
def check_directory(data: dict = Body(...)):
    target = checked_path(data["path"], True)
    if not target.is_dir():
        raise ValueError("请选择目录")
    try:
        with tempfile.TemporaryFile(dir=target) as stream:
            stream.write(b"anitrick")
        writable = True
    except OSError:
        writable = False
    import shutil
    usage = shutil.disk_usage(target)
    return {"readable": True, "writable": writable, "free": usage.free, "total": usage.total}


def work_view(db, work):
    return work_views(db, [work])[0]


@router.get("/works", response_model=list[WorkView] | WorksPage)
def works(q: str = "", kind: str = "", status: str = "", library_id: str = "",
          page: int = Query(default=0, ge=0), page_size: int = Query(default=24, ge=1, le=100)):
    with session() as db:
        query = select(Work).order_by(Work.created_at.desc(), Work.id.desc())
        if q:
            query = query.where(Work.title.contains(q) | Work.original_title.contains(q))
        if kind:
            query = query.where(Work.kind == kind)
        if library_id:
            files_in_library = select(MediaFile.id).where(
                MediaFile.work_id == Work.id, MediaFile.library_id == library_id, MediaFile.state != "missing",
            ).exists()
            query = query.where((Work.library_id == library_id) | files_in_library)
        if status == "missing":
            query = query.where(select(Episode.id).where(Episode.work_id == Work.id, missing_episode()).exists())
        elif status == "unmatched":
            query = query.where(Work.confirmed.is_(False))
        if page:
            total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
            page = min(page, max(1, math.ceil(total / page_size)))
            query = query.offset((page - 1) * page_size).limit(page_size)
        result = work_views(db, list(db.scalars(query)))
        if not page:
            return result
        updating = db.scalar(select(Job.id).where(Job.kind.in_(["scan", "organize", "archive", "download", "refresh_metadata"]),
            Job.state.in_(["queued", "running"])).limit(1)) is not None
        return {"items": result, "page": page, "page_size": page_size, "total": total, "updating": updating}


@router.get("/works/{identity}")
def work_detail(identity: str, compact: bool = False):
    from .source_library import website_sources
    with session() as db:
        work = get(db, Work, identity)
        return {**work_view(db, work), "episodes": episode_status(db, identity),
            "updating": db.scalar(select(Job.id).where(Job.state.in_(["queued", "running"]),
                Job.kind.in_(["scan", "organize", "archive", "download", "refresh_metadata", "upscale"])).limit(1)) is not None,
            "airing": get_setting(db, "airing:" + identity),
            "website_bindings": get_setting(db, "website_bindings:" + identity), "website_sources": website_sources(db, identity),
            "subscriptions": [row(s) for s in db.scalars(select(Subscription).where(Subscription.work_id == identity, Subscription.kind == "kazumi"))],
            "metadata_source": metadata_source(db, identity), "metadata_refresh": get_setting(db, "metadata_refresh:" + identity),
            "source_episodes": get_setting(db, "source_episodes:" + identity + ":bangumi").get("episodes", []),
            "season_sources": get_setting(db, "source_episodes:" + identity + ":bangumi").get("subjects", {}),
            "seasons": [row(s) for s in db.scalars(select(Season).where(Season.work_id == identity))],
            "files": file_summaries(db, select(MediaFile).where(MediaFile.work_id == identity)) if compact else
                [row(f) for f in db.scalars(select(MediaFile).where(MediaFile.work_id == identity))],
            "mappings": [row(m) for m in db.scalars(select(EpisodeMapping).where(EpisodeMapping.work_id == identity))]}


@router.post("/works/{identity}/refresh")
def refresh_work(identity: str):
    with session() as db:
        get(db, Work, identity)
        if not metadata_source(db, identity).get("provider"):
            raise ValueError("请先匹配作品")
        return row(enqueue(db, "refresh_metadata", {"work_id": identity}))


@router.put("/works/{identity}")
def edit_work(identity: str, data: dict = Body(...)):
    with session() as db:
        work = get(db, Work, identity)
        policy = metadata_source(db, identity)
        locked = set(policy.get("locked_fields", []))
        for key in ["title", "original_title", "year", "overview", "poster", "backdrop", "library_id", "related"]:
            if key in data:
                if getattr(work, key) != data[key]:
                    locked.add(key)
                setattr(work, key, data[key])
        set_setting(db, "metadata_source:" + identity, {**policy, "locked_fields": sorted(locked)})
        for provider, external in data.get("external_ids", {}).items():
            if external:
                bind_identity(db, work, provider, str(external))
            else:
                db.execute(delete(ExternalIdentity).where(ExternalIdentity.work_id == work.id,
                    ExternalIdentity.provider == provider, ExternalIdentity.scope == "work"))
        if "confirmed" in data:
            work.confirmed = bool(data["confirmed"])
        return work_view(db, work)


@router.put("/works/{identity}/mappings")
def save_mappings(identity: str, data: list[dict] = Body(...)):
    with session() as db:
        get(db, Work, identity)
        db.execute(delete(EpisodeMapping).where(EpisodeMapping.work_id == identity))
        seen = set()
        for value in data:
            if int(value["season"]) < 0 or int(value["episode"]) < 0:
                raise ValueError("季集编号不能为负数")
            key = (value["source"], str(value["source_episode"]))
            if key in seen:
                raise ValueError("同一来源编号只能对应一集")
            seen.add(key)
            mapping = db.scalar(select(EpisodeMapping).where(EpisodeMapping.work_id == identity,
                EpisodeMapping.source == value["source"], EpisodeMapping.source_episode == str(value["source_episode"])))
            if not mapping:
                mapping = EpisodeMapping(work_id=identity, source=value["source"], source_episode=str(value["source_episode"]), season=int(value["season"]), episode=int(value["episode"]))
                db.add(mapping)
            else:
                mapping.season, mapping.episode = int(value["season"]), int(value["episode"])
        return {"ok": True}


@router.get("/metadata/search")
async def metadata_search(q: str, provider: str = "tmdb", kind: str = "tv"):
    if provider not in PROVIDERS or kind not in {"tv", "movie"}:
        raise ValueError("无效的来源或媒体类型")
    return await PROVIDERS[provider]().search(q, kind)


@router.get("/metadata/{provider}/{identity}")
async def metadata_detail(provider: str, identity: str, kind: str = "tv"):
    if provider not in PROVIDERS:
        raise ValueError("该 ID 支持手动保存；详情查询请使用 TMDB 或 Bangumi")
    detail = await PROVIDERS[provider]().detail(identity, kind)
    def groups():
        with session() as db:
            return grouping_matches(db, detail)
    return {**detail, "group_matches": await asyncio.to_thread(groups)}


@router.post("/metadata/import")
async def metadata_import(data: dict = Body(...)):
    provider = data.get("provider", "tmdb")
    if provider not in PROVIDERS:
        raise ValueError("不支持的元数据来源")
    detail = await PROVIDERS[provider]().detail(str(data["external_id"]), data.get("kind", "tv"))
    return await asyncio.to_thread(save_metadata_import, data, detail, provider)


def save_metadata_import(data, detail, provider):
    with session(immediate=True) as db:
        work_id = data.get("work_id")
        selected_files = [get(db, MediaFile, value["id"]) for value in data.get("files", [])]
        from .file_tasks import assert_files_idle
        assert_files_idle(db, [f.id for f in selected_files])
        previous_ids = {f.work_id for f in selected_files if f.work_id}
        if not work_id:
            existing = find_identity(db, provider, data["external_id"], detail["kind"])
            work_id = existing.work_id if existing else None
            if not work_id:
                matches = grouping_matches(db, detail)
                if len(matches) == 1 and matches[0]["exact"]:
                    work_id = matches[0]["work_id"]
                elif matches and not (data.get("allow_new") and all(m.get("candidate") for m in matches)):
                    raise ValueError("发现已录入的关联作品，请确认所属作品和目标季")
        if not work_id and len(previous_ids) == 1:
            previous = db.get(Work, next(iter(previous_ids)))
            all_ids = set(db.scalars(select(MediaFile.id).where(MediaFile.work_id == previous.id)))
            if not previous.confirmed and previous.kind == detail["kind"] and all_ids <= {f.id for f in selected_files}:
                work_id = previous.id
        library_id = data.get("library_id") or (selected_files[0].library_id if selected_files else None)
        work = save_metadata(db, detail, work_id, library_id, target_season=data.get("season"),
            binding_mode=data.get("binding_mode", "replace"), replace_subject=data.get("replace_subject"),
            episode_offset=data.get("episode_offset"))
        set_setting(db, "metadata_refresh:" + work.id, {"checked_at": now(), "updated_at": now(), "error": ""})
        for value in data.get("files", []):
            media = get(db, MediaFile, value["id"])
            media.work_id, media.state = work.id, "matched"
            if media.error.startswith("自动匹配："):
                media.error = ""
            apply_episode_mapping(media, value)
        db.flush()
        for previous_id in previous_ids - {work.id}:
            previous = db.get(Work, previous_id)
            if previous and not previous.confirmed and not any(db.scalar(select(model.id).where(model.work_id == previous_id))
                    for model in [MediaFile, Subscription, DownloadTask]):
                for model in [Episode, Season, EpisodeMapping, ExternalIdentity]:
                    db.execute(delete(model).where(model.work_id == previous_id))
                db.delete(previous)
        return {**work_view(db, work), "source_episodes": detail.get("source_episodes", [])}


@router.get("/discover")
async def discover(mode: str = "trending", q: str = "", day: int = 0, offset: int = 0, tag: str = ""):
    provider = Bangumi()
    if offset < 0:
        raise ValueError("无效分页")
    result = await provider.discover(mode, day, offset, tag, q)
    def identify():
        with session() as db:
            index = series_index(db)
        # All Bangumi candidates can share this snapshot, without per-card DB queries.
        for item in result:
            matches = grouping_matches(None, item, index)
            item["work_id"] = next((m["work_id"] for m in matches if m["exact"]), None)
            item["group_matches"] = matches
        return index
    index = await asyncio.to_thread(identify)
    for item in result:
        item["grouping_pending"] = bool(index) and not any(not m.get("candidate") for m in item["group_matches"])
    return result


@router.post("/discover/associations")
async def discover_associations(data: dict = Body(...)):
    ids = data.get("ids", [])
    if not isinstance(ids, list) or len(ids) > 24 or any(not isinstance(i, str) or not i.isdigit() for i in ids):
        raise ValueError("每次最多查询 24 个有效条目 ID")
    def snapshot():
        with session() as db:
            return series_index(db)
    index = await asyncio.to_thread(snapshot)
    results = [{"provider": "bangumi", "kind": "tv", "external_id": identity} for identity in dict.fromkeys(ids)]
    semaphore = asyncio.Semaphore(3)
    async def identify(item):
        matches = grouping_matches(None, item, index)
        if not matches and any(w["ids"] for w in index):
            async with semaphore:
                item.update(await Bangumi().related(item["external_id"]))
            matches = grouping_matches(None, item, index)
        item.update(group_matches=matches, grouping_pending=False,
            work_id=next((m["work_id"] for m in matches if m["exact"]), None))
    async with metadata_requests():
        try:
            async with asyncio.timeout(8):
                await gather_metadata(*(identify(item) for item in results))
        except TimeoutError:
            for item in results:
                if "group_matches" not in item:
                    item.update(group_matches=[], grouping_pending=False, related_warning="关联查询超时，可在录入时重新确认")
    return results


@router.get("/discover/cinema")
async def discover_cinema(request: Request, page: int = Query(default=1, ge=1, le=100),
        kind: Literal["", "movie", "tv"] = "", catalog: Literal["", "tmdb", "sources"] = "",
        progressive: bool = False, refresh: int = Query(default=0, ge=0)):
    from .vod import browse_cinema
    if progressive:
        return await request.app.state.cinema.get(page, kind, catalog, refresh)
    return await browse_cinema(page, kind, catalog)


@router.get("/files")
def files(status: str = "", q: str = "", review: bool = False, page: int = Query(default=0, ge=0)):
    with session() as db:
        items = [item for item in file_views(db, compact=bool(page))
            if (not q or q.casefold() in item["path"].casefold())
            and (not (review or status == "pending") or item["needs_attention"])
            and (not status or status == "pending" or
                 (item["attention_state"] if review or status in {"conflict", "failed", "unmapped"} else item["state"]) == status)]
        return group_rows(items, page)


@router.put("/files/{identity}")
def edit_file(identity: str, data: dict = Body(...)):
    with session() as db:
        from .file_tasks import assert_files_idle
        assert_files_idle(db, [identity])
        item = get(db, MediaFile, identity)
        if "work_id" in data:
            item.work_id = data["work_id"]
        apply_episode_mapping(item, data)
        if item.error.startswith("自动匹配："):
            item.error = ""
        item.state = "matched" if item.work_id and get(db, Work, item.work_id).confirmed else "unmatched"
        return row(item)


@router.post("/organization/preview")
def preview_organization(data: dict = Body(...)):
    with session() as db:
        return row(make_plan(db, data["file_ids"], data.get("library_id"), data.get("templates")))


@router.get("/organization")
def organization_plans():
    with session() as db:
        return [row(p) for p in db.scalars(select(OrganizationPlan).order_by(OrganizationPlan.created_at.desc()).limit(50))]


@router.post("/organization/{identity}/execute")
def execute_organization(identity: str):
    with session() as db:
        plan = get(db, OrganizationPlan, identity)
        if any(e["status"] == "conflict" for e in plan.entries):
            raise ValueError("请解决冲突后重新预览")
        file_ids = {e["file_id"] for e in plan.entries}
        from .file_tasks import assert_files_idle
        assert_files_idle(db, file_ids)
        downloads = [t for t in db.scalars(select(DownloadTask)) if file_ids.intersection(t.details.get("file_ids", []))]
        if downloads:
            return row(enqueue(db, "organize", {"plan_id": identity, "download_ids": [t.id for t in downloads]}))
        return row(enqueue(db, "organize", {"plan_id": identity}))


@router.get("/organization/history")
def organization_history(page: int = Query(default=0, ge=0)):
    with session() as db:
        return group_rows(history_entries(db), page)


@router.post("/organization/history/cleanup")
def clear_organization_history(data: OrganizationCleanupInput):
    with session() as db:
        return cleanup_history(db, data.ids)


def downloader_view(item):
    return {**row(item, ["credentials"]), "credentials_configured": bool(item.credentials), "capabilities": capabilities(item.kind)}


@router.get("/downloaders")
def downloaders():
    with session() as db:
        return [{**downloader_view(d), "health": get_setting(db, "downloader_health:" + d.id)} for d in db.scalars(select(Downloader))]


def validate_downloader(data):
    http_url(data.url)
    if data.options.get("archive_policy") == "seed" and float(data.options.get("seed_ratio", 1)) <= 0:
        raise ValueError("做种分享率目标必须大于零")
    for mapping in data.options.get("path_mappings", []):
        checked_path(mapping["local"], True)
        if not mapping.get("remote"):
            raise ValueError("路径映射需要下载器中的目录前缀")
    if data.kind == "aria2" and data.options.get("archive_policy") == "seed" and float(data.options.get("seed_ratio", 0)) <= 0:
        raise ValueError("aria2 的做种等待需要设置正数分享率目标")


@router.post("/downloaders")
def create_downloader(data: DownloaderInput):
    validate_downloader(data)
    with session() as db:
        item = Downloader(**{**data.model_dump(), "credentials": encrypt(data.credentials)})
        db.add(item)
        db.flush()
        return downloader_view(item)


@router.put("/downloaders/{identity}")
def edit_downloader(identity: str, data: DownloaderInput):
    validate_downloader(data)
    with session() as db:
        item = get(db, Downloader, identity)
        for key in ["name", "url", "enabled", "options"]:
            setattr(item, key, getattr(data, key))
        if data.kind != item.kind:
            raise ValueError("已有下载器的类型不能更换")
        if data.credentials:
            item.credentials = encrypt({**decrypt(item.credentials), **data.credentials})
        return downloader_view(item)


@router.post("/downloaders/{identity}/test")
async def test_downloader(identity: str):
    with session() as db:
        item = get(db, Downloader, identity)
    async with adapter(item) as remote:
        tasks = await remote.tasks()
    with session() as db:
        set_setting(db, "downloader_health:" + identity, {"ok": True, "error": ""})
    return {"ok": True, "tasks": len(tasks)}


@router.get("/downloaders/{identity}/configuration")
async def downloader_configuration(identity: str):
    with session() as db:
        item = get(db, Downloader, identity)
    async with adapter(item) as remote:
        return await remote.configuration()


@router.put("/downloaders/{identity}/configuration")
async def save_downloader_configuration(identity: str, data: dict = Body(...)):
    with session() as db:
        item = get(db, Downloader, identity)
    async with adapter(item) as remote:
        return await remote.configuration(data)


@router.get("/downloaders/{identity}/tasks")
async def remote_tasks(identity: str):
    with session() as db:
        item = get(db, Downloader, identity)
    async with adapter(item) as remote:
        return await remote.tasks()


@router.get("/downloaders/{identity}/tasks/{remote_id}/files")
async def remote_files(identity: str, remote_id: str):
    with session() as db:
        item = get(db, Downloader, identity)
    async with adapter(item) as remote:
        return await remote.files(remote_id)


@router.post("/downloaders/{identity}/tasks/{remote_id}/{action}")
async def remote_action(identity: str, remote_id: str, action: str, data: dict = Body(default={})):
    with session() as db:
        item = get(db, Downloader, identity)
    async with adapter(item) as remote:
        if action == "select":
            task = next((t for t in await remote.tasks() if t["id"] == remote_id), None)
            if not task or task["complete"]:
                raise ValueError("下载已完成或任务不存在，文件列表只读")
            if task["state"] != "paused":
                raise ValueError("请先暂停下载，再调整下载文件")
            files = await remote.files(remote_id)
            indices = data.get("indices", [])
            if not indices or not set(indices).issubset({f["index"] for f in files}):
                raise ValueError("请选择有效的下载文件")
        await remote.action(remote_id, action, **data)
    return {"ok": True}


@router.post("/downloads/torrent")
async def upload_torrent(file: UploadFile = File(...)):
    from .torrents import create_preview
    content = await file.read(8 * 1024 * 1024 + 1)
    with session() as db:
        return {**create_preview(db, content), "filename": file.filename}


@router.post("/downloads/torrent/preview")
async def preview_torrent_url(data: dict = Body(...)):
    from .torrents import create_preview, fetch_torrent
    content = await fetch_torrent(data["url"])
    with session() as db:
        return create_preview(db, content)


@router.post("/downloads/torrent/confirm")
def confirm_torrent(data: dict = Body(...)):
    with session() as db:
        preview = get(db, TorrentPreview, data["preview_id"])
        if preview.task_id:
            return {"id": preview.task_id, "created": False}
        if preview.expires_at < now():
            raise ValueError("种子预览已过期，请重新上传")
        selected = data.get("selected_ids", [])
        if not selected or not set(selected).issubset({f["id"] for f in preview.files}):
            raise ValueError("请至少选择一个有效文件")
        inputs = DownloadInput(**{**data, "uri": preview.uri, "resource_type": "auto"})
        task, created = enqueue_download(db, inputs)
        if created:
            task.details = {**task.details, "selected_paths": [f for f in preview.files if f["id"] in selected]}
        preview.task_id = task.id
        return {"id": task.id, "created": created}


@router.get("/downloads")
def downloads(include_cleaned: bool = False, page: int = Query(default=0, ge=0), status: str = "", season_pages: str = "{}"):
    from .download_control import actions
    with session() as db:
        query = download_query(status, include_cleaned)
        summary_query = select(func.count(), func.coalesce(func.sum(DownloadTask.speed), 0)).where(
            DownloadTask.cleaned_at.is_(None), DownloadTask.state == "downloading")
        count, speed = db.execute(summary_query).one()
        pagination = None
        if page:
            query, pagination = task_page(db, query, DownloadTask, DownloadTask.work_id, DownloadTask.season, page, season_pages)
        tasks = list(db.scalars(query))
        titles = {w.id: w.title for w in db.scalars(select(Work).where(Work.id.in_({t.work_id for t in tasks if t.work_id})))}
        items = [{**row(t, ["details", "uri"]), "actions": actions(t), "work_title": titles.get(t.work_id, ""), "download_complete": t.progress >= 1,
            "can_cleanup": t.state in {"archived", "failed", "cancelled"} or (t.state == "completed" and not t.library_id),
            "details": {k: v for k, v in t.details.items() if k not in {"headers_secret"}}} for t in tasks]
        return {"items": items, **pagination, "summary": {"downloading": count, "speed": speed}} if pagination else items


def download_query(status="", include_cleaned=False):
    query = select(DownloadTask).order_by(DownloadTask.created_at.desc(), DownloadTask.id.desc())
    if not include_cleaned:
        query = query.where(DownloadTask.cleaned_at.is_(None))
    if status:
        states = {"downloading": ["downloading", "resolving"], "paused": ["paused", "pausing"]}.get(status, [status])
        query = query.where(DownloadTask.state.in_(states))
    return query


@router.get("/downloads/selection")
def download_selection(work_id: str, season: str = "", status: str = ""):
    with session() as db:
        return task_selection(db, download_query(status), DownloadTask, DownloadTask.work_id, DownloadTask.season, work_id, season)


@router.post("/downloads/{identity}/cleanup")
async def cleanup_download(identity: str):
    with session() as db:
        task = get(db, DownloadTask, identity)
        if task.cleaned_at:
            return {"ok": True}
        if task.state not in {"archived", "failed", "cancelled"} and not (task.state == "completed" and not task.library_id):
            raise ValueError("请先完成下载及归档处理，再清理任务")
        assert_download_idle(db, identity)
        downloader = db.get(Downloader, task.downloader_id) if task.downloader_id else None
    if downloader and task.remote_id and not task.details.get("detached"):
        async with adapter(downloader) as remote:
            if any(t["id"] == task.remote_id for t in await remote.tasks()):
                await remote.action(task.remote_id, "remove")
    with session() as db:
        task = get(db, DownloadTask, identity)
        assert_download_idle(db, identity)
        task.cleaned_at = now()
        task.details = {**task.details, "detached": True}
    return {"ok": True}


@router.post("/downloads")
def create_download(data: DownloadInput):
    with session() as db:
        task, created = enqueue_download(db, data, recover=True)
        return {"id": task.id, "created": created}


@router.post("/downloads/sync")
def sync_downloads():
    with session() as db:
        return row(enqueue(db, "sync_downloads", {}))


@router.get("/downloads/{identity}")
def download_settings(identity: str):
    from .download_control import actions
    with session() as db:
        task = get(db, DownloadTask, identity)
        work = db.get(Work, task.work_id) if task.work_id else None
        rule = db.get(Rule, task.details["rule_id"]) if task.details.get("rule_id") else None
        selection = task.details.get("source_selection") or {}
        return {**row(task, ["details"]), "actions": actions(task),
            "can_cleanup": task.state in {"archived", "failed", "cancelled"} or (task.state == "completed" and not task.library_id),
            **{key: task.details.get(key) for key in ["resource_type", "episode_end"]},
            "origin": task.details.get("origin", "subscription" if task.details.get("auto_organize") else "manual"),
            "work_title": work.title if work else "", "work_kind": work.kind if work else "",
            "source_info": {"name": rule.name if rule else "", "road": selection.get("road_name") or (
                f"线路 {selection['road'] + 1}" if isinstance(selection.get("road"), int) else ""),
                "episode": selection.get("title", ""), "work_url": selection.get("source", ""),
                "url": task.uri if task.uri.startswith(("http://", "https://")) else "",
                "is_page": task.details.get("resource_type") == "page"},
            "builtin": bool(task.details.get("builtin")),
            "work_confirmed": bool(work and work.confirmed)}


@router.put("/downloads/{identity}")
def edit_download(identity: str, data: DownloadEditInput):
    from .resources import resource_key
    from .transfers import reset_source, validate_download
    with session() as db:
        task = get(db, DownloadTask, identity)
        if task.cleaned_at:
            raise ValueError("任务已清理，历史记录只读")
        if task.state not in {"failed", "cancelled"}:
            raise ValueError("只有失败或已取消的下载可以修改设置")
        if task.details.get("file_ids") or task.progress >= 1:
            raise ValueError("下载已完成，请在整理页面处理")
        if any(job.payload.get("task_id") == identity for job in db.scalars(select(Job).where(
                Job.kind == "download", Job.state.in_(["queued", "running"])) )):
            raise ValueError("下载任务仍在执行，请稍后修改")
        if task.remote_id and (task.downloader_id != data.downloader_id or task.uri != data.uri
                or task.details.get("resource_type", "auto") != data.resource_type):
            raise ValueError("远端仍有此任务，请先移除任务并保留文件，再更换下载器或资源")
        origin = task.details.get("origin", "subscription" if task.details.get("auto_organize") else "manual")
        candidate = DownloadInput(**data.model_dump(), work_id=task.work_id, origin=origin, builtin=task.details.get("builtin", False))
        auto_organize = validate_download(db, candidate)
        key = resource_key(data.uri)
        if db.scalar(select(DownloadTask).where(DownloadTask.resource_key == key, DownloadTask.id != identity)):
            raise ValueError("该资源已有下载任务，请修改现有任务")
        if task.uri != data.uri or task.details.get("resource_type", "auto") != data.resource_type:
            reset_source(task)
        details = {**task.details, "resource_type": data.resource_type, "episode_end": data.episode_end,
                   "auto_organize": auto_organize, "origin": origin}
        if task.uri != data.uri:
            details.update(rule_id=None, headers_secret=encrypt({}), selected_files=[], selected_paths=[], selection_applied=False)
        if data.preview_id:
            preview = get(db, TorrentPreview, data.preview_id)
            if preview.uri != data.uri or preview.expires_at < now():
                raise ValueError("种子预览不匹配或已过期")
            if not data.selected_ids or not set(data.selected_ids).issubset({f["id"] for f in preview.files}):
                raise ValueError("请至少选择一个有效文件")
            details.update(selected_paths=[f for f in preview.files if f["id"] in data.selected_ids], selection_applied=False)
        for key, value in data.model_dump(exclude={"episode_end", "resource_type", "preview_id", "selected_ids"}).items():
            setattr(task, key, value)
        task.resource_key, task.details, task.episode_key = resource_key(data.uri), details, None
        return {"id": task.id, "message": "设置已保存，可重试下载"}


def prepare_download_action(identity, data):
    from .download_control import actions, builtin, jobs_for, local_action
    action = data["action"]
    with session(immediate=True) as db:
        item = get(db, DownloadTask, identity)
        downloader = db.get(Downloader, item.downloader_id) if item.downloader_id else None
        remote_id = item.remote_id
        if item.cleaned_at:
            raise ValueError("任务已清理，历史记录只读")
        if item.progress >= 1 and action in {"pause", "resume", "cancel"}:
            raise ValueError("下载已完成，请处理归档或清理任务")
        if action == "retry":
            if item.state not in {"failed", "cancelled"}:
                raise ValueError("只有失败或已取消任务可以重试")
            assert_download_idle(db, identity)
            from .transfers import reserve_episode
            reserve_episode(db, item)
            item.state, item.error = "queued", ""
            return {"result": row(enqueue(db, "download", {"task_id": identity}))}
        if action not in {"pause", "resume", "cancel"}:
            raise ValueError("不支持的操作")
        if (action == "pause" and item.state in {"paused", "pausing"}) or (action == "cancel" and item.state == "cancelled"):
            return {"result": {"ok": True}}
        if action not in actions(item):
            raise ValueError("当前状态不能执行此操作")
        if builtin(item) or not remote_id:
            if not builtin(item) and action != "cancel" and any(j.state == "running" for j in jobs_for(db, identity)):
                raise ValueError("正在提交下载，请稍后暂停")
            local_action(db, item, action)
            return {"result": {"ok": True}}
    return {"downloader": downloader, "remote_id": remote_id}


@router.post("/downloads/{identity}/action")
async def download_action(identity: str, data: dict = Body(...)):
    prepared = await asyncio.to_thread(prepare_download_action, identity, data)
    if "result" in prepared:
        return prepared["result"]
    downloader, remote_id, action = prepared["downloader"], prepared["remote_id"], data["action"]
    if downloader and remote_id:
        async with adapter(downloader) as remote:
            await remote.action(remote_id, "remove" if action == "cancel" else action)
    def save_state():
        with session() as db:
            item = db.get(DownloadTask, identity)
            item.state = {"cancel": "cancelled", "pause": "paused", "resume": "downloading"}[action]
            if action == "cancel":
                item.remote_id = ""
                item.episode_key = None
            if action in {"cancel", "pause"}:
                item.speed, item.eta = 0, None
    await asyncio.to_thread(save_state)
    return {"ok": True}


@router.post("/downloads/batch")
async def batch_downloads(data: dict = Body(...)):
    from .download_control import actions
    identities = list(dict.fromkeys(data.get("ids", [])))
    if not identities or len(identities) > 2000:
        raise ValueError("请选择 1–2000 个任务")
    action = data.get("action")
    if action not in {"retry", "pause", "resume", "cancel", "cleanup"}:
        raise ValueError("不支持的操作")
    results = []
    for identity in identities:
        try:
            with session() as db:
                if action not in actions(get(db, DownloadTask, identity)):
                    results.append({"id": identity, "ok": True, "skipped": True})
                    continue
            if action == "cleanup":
                await cleanup_download(identity)
            else:
                await download_action(identity, {"action": action})
            results.append({"id": identity, "ok": True})
        except Exception as exc:
            results.append({"id": identity, "ok": False, "error": str(exc)})
    return {"results": results}


@router.post("/downloads/adopt")
async def adopt_download(data: dict = Body(...)):
    with session() as db:
        downloader = get(db, Downloader, data["downloader_id"])
    async with adapter(downloader) as remote:
        item = next((r for r in await remote.tasks() if r["id"] == data["remote_id"]), None)
    if not item:
        raise ValueError("下载器任务不存在")
    with session() as db:
        existing = db.scalar(select(DownloadTask).where(DownloadTask.downloader_id == downloader.id, DownloadTask.remote_id == item["id"]))
        if existing:
            return {"id": existing.id}
        task = DownloadTask(downloader_id=downloader.id, remote_id=item["id"], title=item["name"],
            resource_key="adopt:" + downloader.id + ":" + item["id"], uri="", state=item["state"],
            work_id=data.get("work_id"), library_id=data.get("library_id"), season=data.get("season"), episode=data.get("episode"))
        db.add(task)
        db.flush()
        return {"id": task.id}


@router.get("/feeds")
def feeds():
    with session() as db:
        return [row(f) for f in db.scalars(select(Feed))]


@router.post("/feeds")
def create_feed(data: dict = Body(...)):
    with session() as db:
        feed = Feed(name=data["name"], url=http_url(data["url"]))
        db.add(feed)
        db.flush()
        enqueue(db, "feed", {"feed_id": feed.id})
        return row(feed)


@router.post("/feeds/{identity}/refresh")
def update_feed(identity: str):
    with session() as db:
        get(db, Feed, identity)
        return row(enqueue(db, "feed", {"feed_id": identity}))


@router.put("/feeds/{identity}")
def edit_feed(identity: str, data: dict = Body(...)):
    with session() as db:
        feed = get(db, Feed, identity)
        if "url" in data:
            feed.url = http_url(data["url"])
        if "name" in data:
            feed.name = str(data["name"]).strip() or feed.name
        if "enabled" in data:
            feed.enabled = bool(data["enabled"])
        return row(feed)


@router.get("/resources")
def resources(q: str = ""):
    with session() as db:
        query = select(Resource).order_by(Resource.created_at.desc()).limit(200)
        if q:
            query = query.where(Resource.title.contains(q))
        return [row(r) for r in db.scalars(query)]


@router.get("/subscriptions")
def subscriptions():
    from .catalog import active_episode
    with session() as db:
        result = []
        items = list(db.scalars(select(Subscription).order_by(Subscription.created_at.desc())))
        if not items:
            return result
        ids = {item.work_id for item in items}
        works = {work["id"]: work for work in work_views(db, list(db.scalars(select(Work).where(Work.id.in_(ids)))))}
        counts = {(identity, season): (total, collected) for identity, season, total, collected in db.execute(
            select(Episode.work_id, Episode.season, func.count(), func.sum(case((episode_presence(), 1), else_=0)))
            .where(Episode.work_id.in_(ids), active_episode()).group_by(Episode.work_id, Episode.season))}
        statuses = {setting.key: setting.value for setting in db.scalars(select(Setting).where(
            Setting.key.in_(["subscription_completed:" + item.id for item in items])))}
        for item in items:
            total, collected = counts.get((item.work_id, item.season), (0, 0))
            status = statuses.get("subscription_completed:" + item.id, {})
            completed = bool(status.get("completed"))
            result.append({**row(item), "work": works[item.work_id],
                "completed": completed,
                "cancelled": bool(status.get("cancelled")) or (not item.enabled and not completed),
                "season_collected": collected, "season_total": total,
                "next_check": (item.next_check or ((datetime.fromisoformat(item.last_checked) + timedelta(minutes=item.interval_minutes)).isoformat() if item.last_checked else None)) if item.enabled else None})
        return result


def check_subscription_input(db, data):
    from .airing import season_airing
    if data.kind == "kazumi" and data.enabled and season_airing(db, data.work_id, data.season).get("ended"):
        raise ValueError("本季已完结，请使用补全资源")
    work = get(db, Work, data.work_id)
    if not work.confirmed:
        raise ValueError("请先确认作品匹配")
    if data.kind == "kazumi" and work.kind == "movie":
        raise ValueError("电影请直接下载，无需追番")
    try:
        ZoneInfo(data.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("请选择有效的 IANA 时区")
    if data.kind == "rss":
        get(db, Downloader, data.downloader_id)
        if data.filters.get("kazumi") or data.binding:
            raise ValueError("RSS 与网站追番请分别创建")
    library = get(db, Library, data.library_id)
    if library.kind != work.kind:
        raise ValueError("媒体库类型不匹配")


@router.post("/subscriptions")
async def create_subscription(data: SubscriptionInput):
    from .websites import binding_from, next_due, website_snapshot
    from .source_library import save_website_source, source_key
    snapshot = None
    if "timezone" not in data.model_fields_set:
        data.timezone = os.getenv("TZ") or "Asia/Hong_Kong"
    with session() as db:
        check_subscription_input(db, data)
    if data.kind == "kazumi":
        website = WebsiteInput(work_id=data.work_id, library_id=data.library_id, season=data.season, **data.binding)
        snapshot = await website_snapshot(website)
        if snapshot.get("unconfirmed"):
            raise ValueError("无法建立追踪起点，请先在补全预览中修正集数映射")
        data.downloader_id = None
        if "schedule_kind" not in data.model_fields_set:
            data.schedule_kind = "daily"
    with session(immediate=True) as db:
        item = None
        if data.kind == "kazumi":
            for existing in db.scalars(select(Subscription).where(Subscription.kind == "kazumi",
                    Subscription.work_id == data.work_id, Subscription.season == data.season)):
                if source_key(existing.binding.get("rule_id"), existing.binding.get("source", "")) != source_key(data.binding.get("rule_id"), data.binding.get("source", "")):
                    continue
                if existing.enabled:
                    return row(existing)
                item = item or existing
        if item is None:
            item = Subscription(**data.model_dump())
        else:
            for key, value in data.model_dump().items():
                setattr(item, key, value)
        if snapshot:
            item.binding = binding_from(website, snapshot)
            item.baseline = max((e["episode"] for e in snapshot["entries"] if e.get("episode") is not None and e["state"] != "unmapped"), default=0)
            item.next_check = next_due(item)
            item.last_result = f"从第 {item.baseline} 集之后追踪"
            save_website_source(db, website)
        db.add(item)
        db.flush()
        if item.kind == "kazumi" and item.enabled:
            set_setting(db, "subscription_completed:" + item.id, {"completed": False})
        return row(item)


@router.put("/subscriptions/{identity}")
async def edit_subscription(identity: str, data: SubscriptionInput):
    from .websites import binding_from, next_due, validate_target, website_snapshot
    from .source_library import save_website_source, source_key
    with session() as db:
        check_subscription_input(db, data)
        item = get(db, Subscription, identity)
        if item.kind != data.kind:
            raise ValueError("追番方式不能直接切换，请新建对应类型的订阅")
        mapping_keys = ("rule_id", "source", "road", "road_name", "episode_offset", "mappings")
        rebind = item.kind == "kazumi" and (any(item.binding.get(key) != data.binding.get(key) for key in mapping_keys)
            or item.season != data.season or item.work_id != data.work_id or (data.enabled and not item.enabled))
        schedule_changed = (item.schedule_kind, item.timezone, item.interval_minutes) != (data.schedule_kind, data.timezone, data.interval_minutes)
    snapshot = None
    if rebind:
        website = WebsiteInput(work_id=data.work_id, library_id=data.library_id, season=data.season, **data.binding)
        snapshot = await website_snapshot(website)
        if snapshot.get("unconfirmed"):
            raise ValueError("无法建立追踪起点，请先修正集数映射")
    with session(immediate=True) as db:
        item = get(db, Subscription, identity)
        if data.kind == "kazumi" and data.enabled:
            active = db.scalars(select(Subscription).where(Subscription.kind == "kazumi",
                Subscription.work_id == data.work_id, Subscription.season == data.season,
                Subscription.enabled.is_(True), Subscription.id != identity))
            if any(source_key(s.binding.get("rule_id"), s.binding.get("source", "")) ==
                    source_key(data.binding.get("rule_id"), data.binding.get("source", "")) for s in active):
                raise ValueError("该来源已在追番，请编辑现有设置")
        for key, value in data.model_dump().items():
            setattr(item, key, value)
        if item.kind == "kazumi":
            item.downloader_id = None
            if item.enabled:
                set_setting(db, "subscription_completed:" + item.id, {"completed": False})
        if snapshot:
            item.binding = binding_from(website, snapshot)
            item.baseline = max((e["episode"] for e in snapshot["entries"] if e.get("episode") is not None and e["state"] != "unmapped"), default=0)
        if item.kind == "kazumi":
            website = WebsiteInput(work_id=item.work_id, library_id=item.library_id, season=item.season, **item.binding)
            validate_target(db, website)
            save_website_source(db, website)
        if schedule_changed or (snapshot and item.enabled):
            item.next_check = next_due(item)
        return row(item)


@router.post("/subscriptions/{identity}/cancel")
def cancel_subscription(identity: str):
    with session() as db:
        item = get(db, Subscription, identity)
        item.enabled, item.next_check, item.last_result = False, None, "已取消追番"
        key = "subscription_completed:" + item.id
        set_setting(db, key, {**get_setting(db, key), "cancelled": True})
        return {"ok": True}


@router.get("/subscriptions/defaults")
def subscription_defaults():
    return {"timezone": os.getenv("TZ") or "Asia/Hong_Kong", "schedule_kind": "daily"}


@router.post("/subscriptions/{identity}/check")
def check_subscription(identity: str):
    with session() as db:
        get(db, Subscription, identity)
        return row(enqueue(db, "subscription", {"subscription_id": identity}))


@router.get("/subscriptions/{identity}/preview")
async def preview_subscription_route(identity: str):
    from .websites import availability, website_snapshot
    with session() as db:
        item = get(db, Subscription, identity)
        if item.kind == "rss":
            return preview_subscription(db, item)
        data = WebsiteInput(work_id=item.work_id, library_id=item.library_id, season=item.season, **item.binding)
    snapshot = await website_snapshot(data)
    with session() as db:
        return [{**entry, "accepted": entry["state"] == "missing" and item.baseline is not None and entry["episode"] > item.baseline,
            "reason": entry["reason"] or ("追踪起点之前，请使用补全" if item.baseline is None or entry["episode"] <= item.baseline else "等待检查更新")}
            for entry in availability(db, data, snapshot["entries"])]


@router.post("/resources/search")
def start_resource_search(data: dict = Body(...)):
    from .search import search_groups
    query = str(data.get("q", "")).strip()
    if not query or len(query) > 200:
        raise ValueError("请输入 1–200 个字符的搜索词")
    scope = data.get("scope", "all")
    if scope not in ("all", "website", "vod"):
        raise ValueError("搜索范围无效")
    with session() as db:
        job = Job(kind="resource_search", payload={"q": query}, result={"groups": search_groups(db, scope), "q": query})
        db.add(job)
        db.flush()
        return row(job)


@router.get("/resources/search/{identity}")
def resource_search_status(identity: str):
    from .source_library import source_bindings, source_key
    with session() as db:
        job = get(db, Job, identity)
        if job.kind != "resource_search":
            raise ValueError("搜索不存在")
        bindings = source_bindings(db)
        result = {**job.result, "groups": [{**group, "items": [
            {**item, **bindings.get(source_key(group.get("rule_id"), item.get("source", "")), {})}
            for item in group.get("items", [])]} for group in job.result.get("groups", [])]}
        return {**row(job), "result": result}


@router.post("/resources/collect")
async def collect_resource(data: SourceCollectInput):
    from .source_library import collect_source, website_sources
    identity = await collect_source(data)
    def result():
        with session() as db:
            work = get(db, Work, identity)
            return {**work_view(db, work), "website_bindings": get_setting(db, "website_bindings:" + identity), "website_sources": website_sources(db, identity)}
    return await asyncio.to_thread(result)


@router.get("/resources/binding")
def resource_binding(rule_id: str, source: str, work_id: str | None = None, season: int | None = Query(default=None, ge=0)):
    from .source_library import source_binding
    with session() as db:
        return source_binding(db, rule_id, source, work_id, season)


@router.put("/works/{identity}/website-sources")
def save_work_source(identity: str, data: WebsiteInput):
    from .source_library import save_website_source
    from .websites import validate_target
    if identity != data.work_id:
        raise ValueError("来源与目标作品不一致")
    with session(immediate=True) as db:
        validate_target(db, data)
        save_website_source(db, data)
    return {"ok": True}


@router.patch("/works/{identity}/website-sources")
def rename_work_source(identity: str, data: WebsiteSourceLabelInput):
    from .source_library import update_source_label
    with session(immediate=True) as db:
        get(db, Work, identity)
        update_source_label(db, identity, data)
    return {"ok": True}


@router.delete("/works/{identity}/website-sources")
def delete_work_source(identity: str, data: WebsiteSourceDeleteInput):
    from .source_library import remove_website_source
    with session(immediate=True) as db:
        get(db, Work, identity)
        remove_website_source(db, identity, data)
    return {"ok": True}


@router.post("/resources/search/{identity}/retry")
def retry_resource_source(identity: str, data: dict = Body(...)):
    with session() as db:
        job = get(db, Job, identity)
        if job.kind != "resource_search" or job.state in {"queued", "running"}:
            raise ValueError("请等待本次搜索完成")
        groups = job.result["groups"]
        group = next((g for g in groups if g["id"] == data.get("source_id")), None)
        if not group or group["state"] != "failed":
            raise ValueError("请选择失败的来源重试")
        group.update(state="queued", error="")
        job.result, job.state = {**job.result, "groups": groups}, "queued"
        return row(job)


@router.post("/completion/preview")
async def preview_completion(data: WebsiteInput):
    from .websites import website_snapshot
    snapshot = await website_snapshot(data)
    return await asyncio.to_thread(save_completion_preview, data, snapshot)


def save_completion_preview(data, snapshot):
    from .websites import availability, validate_target
    with session(immediate=True) as db:
        validate_target(db, data)
        job = Job(kind="completion_preview", state="completed", payload=data.model_dump(),
            result={**snapshot, "entries": availability(db, data, snapshot["entries"], recover=True)})
        db.add(job)
        db.flush()
        return {"preview_id": job.id, **job.result}


@router.post("/completion/quality")
async def completion_quality(data: dict = Body(...)):
    from .quality import inspect_media, slots
    with session() as db:
        preview = get(db, Job, data.get("preview_id"))
        if preview.kind != "completion_preview" or datetime.fromisoformat(preview.created_at) < datetime.now().astimezone() - timedelta(hours=24):
            raise ValueError("补全预览已过期，请重新选择来源")
        entry = next((e for e in preview.result["entries"] if e["id"] == data.get("entry_id")), None)
        if not entry:
            raise ValueError("请选择有效的剧集")
        rule = get(db, Rule, preview.payload["rule_id"])
        if not rule.enabled:
            raise ValueError("来源已停用")
        document = rule.document
    async with slots:
        try:
            async with asyncio.timeout(95):
                media = await resource_provider(document).resolve(entry["url"])
                return await inspect_media(media)
        except (httpx.HTTPError, TimeoutError, OSError, ValueError):
            return {"videos": [], "size": None, "warning": "暂时无法检测，可重试"}


@router.post("/completion/submit")
def submit_completion(data: dict = Body(...)):
    from .websites import availability, enqueue_website_episode
    from .source_library import save_website_source
    with session(immediate=True) as db:
        preview = get(db, Job, data["preview_id"])
        if preview.kind != "completion_preview" or datetime.fromisoformat(preview.created_at) < datetime.now().astimezone() - timedelta(hours=24):
            raise ValueError("补全预览不存在或已过期，请重新预览")
        target = WebsiteInput(**{**preview.payload, **({"label": data["label"]} if "label" in data else {})})
        ids = data.get("selected_ids", [])
        if not ids or not set(ids).issubset({e["id"] for e in preview.result["entries"]}):
            raise ValueError("请勾选有效的缺集")
        if get(db, Work, target.work_id).kind == "movie" and len(set(ids)) > 1:
            raise ValueError("请选择一个电影版本")
        tasks = []
        # Recheck the catalogue and reservations inside the same transaction.
        entries = [{**e, "state": "missing", "reason": ""} if e["state"] == "missing" else e for e in preview.result["entries"]]
        for entry in availability(db, target, entries, recover=True):
            if entry["id"] in ids and entry["state"] == "missing":
                task, _ = enqueue_website_episode(db, target, entry)
                tasks.append(task.id)
        save_website_source(db, target)
        return {"task_ids": tasks, "added": len(tasks)}


@router.get("/rules")
def rules():
    with session() as db:
        result = []
        for rule in db.scalars(select(Rule)):
            try:
                supported = validate_rule(rule.document)
            except ValueError as error:
                supported = {"warnings": [f"规则需要修正：{error}"]}
            result.append({**row(rule), "capabilities": supported})
        return result


@router.post("/rules")
async def import_rule(data: dict = Body(...)):
    document = data.get("document")
    source_url = data.get("source_url", "")
    if not document and source_url:
        document = await read_json(source_url)
    with session() as db:
        rule = install_document(db, document, source_url)
        return row(rule)


@router.get("/rules/catalog")
async def rule_catalog(refresh: bool = False):
    return await get_catalog(refresh)


@router.post("/rules/sources/import")
async def import_sources(data: dict = Body(...)):
    from .vod import install_sources
    document = data.get("document")
    if document is None and data.get("url"):
        document = await read_json(data["url"])
    with session() as db:
        return install_sources(db, document)


@router.post("/rules/sources/test")
async def test_source(data: dict = Body(...)):
    document = data.get("document", {})
    validate_rule(document)
    query = str(data.get("q", "测试")).strip()
    if not query or len(query) > 200:
        raise ValueError("请输入 1–200 个字符的搜索词")
    try:
        items = await asyncio.wait_for(resource_provider(document).search(query), timeout=20)
    except TimeoutError:
        raise ValueError("来源搜索超时") from None
    return {"count": len(items)}


@router.post("/rules/catalog/install")
async def install_catalog_rule(data: dict = Body(...)):
    return row(await install_from_catalog(str(data.get("name", ""))))


@router.put("/rules/{identity}")
def edit_rule(identity: str, data: dict = Body(...)):
    with session() as db:
        rule = get(db, Rule, identity)
        if "document" in data:
            validate_rule(data["document"])
            rule.document = data["document"]
            rule.name = data["document"]["name"]
        if "source_url" in data:
            rule.source_url = rule_url(data["source_url"]) if data["source_url"] else ""
        if "enabled" in data:
            rule.enabled = bool(data["enabled"])
        return row(rule)


@router.get("/rules/{identity}/search")
async def search_rule(identity: str, q: str):
    with session() as db:
        rule = get(db, Rule, identity)
    if not rule.enabled:
        raise ValueError("该规则已停用")
    return await resource_provider(rule.document).search(q)


@router.get("/rules/{identity}/chapters")
async def rule_chapters(identity: str, source: str, work_id: str | None = None, season: int | None = Query(default=None, ge=0)):
    with session() as db:
        rule = get(db, Rule, identity)
    if not rule.enabled:
        raise ValueError("来源已停用")
    roads = await resource_provider(rule.document).chapters(source)
    if work_id:
        from .websites import playback_chapters
        with session() as db:
            return playback_chapters(db, work_id, identity, source, season, roads)
    return roads


@router.post("/rules/{identity}/resolve")
async def resolve_rule(identity: str, data: dict = Body(...)):
    with session() as db:
        rule = get(db, Rule, identity)
    return await resource_provider(rule.document).resolve(data["url"])


@router.get("/settings")
def read_settings():
    with session() as db:
        providers = get_setting(db, "providers")
        return {"providers": {**{k: v for k, v in providers.items() if k != "secrets"},
            "configured": list(decrypt(providers.get("secrets", "")).keys())},
            "network": get_setting(db, "network"), "naming": get_setting(db, "naming"), "storage": get_setting(db, "storage"),
            "resolver": bool(settings().resolver_url), "roots": [str(p) for p in settings().roots], "version": "0.1.0"}


@router.put("/settings/{section}")
def write_settings(section: str, data: dict = Body(...)):
    if section not in {"providers", "network", "naming", "storage"}:
        raise ValueError("未知设置项")
    with session() as db:
        current = get_setting(db, section)
        if section == "providers":
            credentials = decrypt(current.get("secrets", ""))
            for key in ["tmdb_token", "bangumi_token", "jellyfin_token"]:
                if data.get(key):
                    credentials[key] = data.pop(key)
                else:
                    data.pop(key, None)
            if data.get("jellyfin_url"):
                http_url(data["jellyfin_url"])
            data["secrets"] = encrypt(credentials)
        if section == "network" and data.get("proxy"):
            http_url(data["proxy"])
        if section == "storage" and data.get("download_path"):
            data["download_path"] = str(checked_path(data["download_path"], True))
        if section == "naming":
            for template in data.values():
                template.format(title="示例", year=" (2026)", id=" [tmdbid-1]", season=1, episode=1, ext=".mkv")
        set_setting(db, section, {**current, **data})
    return {"ok": True}


@router.get("/jobs")
def jobs():
    with session() as db:
        return [row(job) for job in db.scalars(select(Job).order_by(Job.created_at.desc()).limit(100))]


@router.post("/jobs/{identity}/retry")
def retry_job(identity: str):
    with session() as db:
        job = get(db, Job, identity)
        if job.state != "failed":
            raise ValueError("仅失败任务可重试")
        if job.kind in {"organize", "archive"}:
            from .file_tasks import assert_files_idle
            plan = get(db, OrganizationPlan, job.payload["plan_id"])
            assert_files_idle(db, [entry["file_id"] for entry in plan.entries], ignore_job=job.id)
        if job.kind == "upscale":
            if job.payload.get("hidden"):
                raise ValueError("任务已清理，请重新选择文件")
            from .file_tasks import assert_files_idle
            assert_files_idle(db, [job.payload["file_id"]], ignore_job=job.id)
            job.payload = {**job.payload, "cancel_requested": False}
        if job.kind == "download":
            from .transfers import reserve_episode
            download = get(db, DownloadTask, job.payload["task_id"])
            if download.cleaned_at:
                raise ValueError("任务已清理，历史记录只读")
            if download.state not in {"failed", "cancelled"}:
                raise ValueError("该下载已由其他操作恢复，请在下载页面查看")
            assert_download_idle(db, download.id)
            reserve_episode(db, download)
            download.state, download.error = "queued", ""
        job.state, job.message = "queued", "等待重试"
        return row(job)


@router.post("/system/backup")
def backup_database():
    directory = settings().config_dir / "backups"
    directory.mkdir(exist_ok=True)
    name = f"anitrick-{datetime.now():%Y%m%d%H%M%S}-{secrets.token_hex(3)}.db"
    with sqlite3.connect(settings().config_dir / "anitrick.db") as source, sqlite3.connect(directory / name) as target:
        source.backup(target)
    return {"name": name, "message": "数据库快照已保存到 /config/backups；完整恢复还需备份 /config/secret.key"}


@router.get("/image")
async def image_proxy(url: str):
    if not url.startswith(("http://", "https://")):
        path = checked_path(url, True)
        if path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
            raise ValueError("不支持的图片类型")
        return FileResponse(path)
    http_url(url)
    key = hashlib.sha256(url.encode()).hexdigest()
    directory = settings().config_dir / "images"
    directory.mkdir(exist_ok=True)
    cached = directory / key
    if cached.exists():
        return FileResponse(cached, media_type=(directory / (key + ".type")).read_text(), headers={"Cache-Control": "private, max-age=86400"})
    async with client() as http:
        async with http.stream("GET", url) as response:
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").split(";")[0]
            if content_type not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
                raise ValueError("无效的图片响应")
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > 20 * 1024 * 1024:
                    raise ValueError("图片超过 20 MB")
    (directory / (key + ".type")).write_text(content_type)
    cached.write_bytes(data)
    return Response(bytes(data), media_type=content_type, headers={"Cache-Control": "private, max-age=86400"})


app.include_router(upscale_router)
app.include_router(playback_router)
app.include_router(watch_progress_router)
app.include_router(rss_router)
app.include_router(router)


@app.get("/{path:path}", include_in_schema=False)
def frontend(path: str):
    if path.startswith("api/"):
        raise HTTPException(404, "接口不存在")
    root = settings().static_dir.resolve()
    candidate = (root / path).resolve()
    if candidate.is_relative_to(root) and candidate.is_file():
        return FileResponse(candidate)
    if (root / "index.html").exists():
        return FileResponse(root / "index.html")
    return JSONResponse({"message": "前端尚未构建，请运行前端开发服务或使用 Docker 镜像"}, status_code=503)
