"""Aggregate feeds: every unseen resource is considered, including the first snapshot."""
from fastapi import APIRouter, Body, Depends
from sqlalchemy import select

from .db import get_setting, session, set_setting
from .models import DownloadTask, Downloader, Episode, Feed, FeedEntry, Library, Resource, Work
from .security import require_admin
from .matching import normalized_title
from .schemas import DownloadInput
from .transfers import enqueue_download

router = APIRouter(prefix="/api/v1/rss", dependencies=[Depends(require_admin)])


@router.get("/feeds")
def feeds():
    with session() as db:
        return [{"id": f.id, "name": f.name, "url": f.url, "enabled": f.enabled, "last_checked": f.last_checked,
                 "error": f.error, **get_setting(db, "rss_policy:" + f.id)} for f in db.scalars(select(Feed))]


@router.put("/feeds/{identity}")
def configure(identity: str, data: dict = Body(...)):
    with session() as db:
        if not db.get(Feed, identity):
            raise ValueError("RSS 不存在")
        library = db.get(Library, data.get("library_id"))
        downloader = db.get(Downloader, data.get("downloader_id"))
        if not library or not downloader or not downloader.enabled:
            raise ValueError("请选择媒体库和可用下载器")
        if data.get("automatic"):
            db.get(Feed, identity).enabled = True
        set_setting(db, "rss_policy:" + identity, {k: data.get(k, "") for k in ["automatic", "library_id", "downloader_id", "include", "exclude"]})
        from .jobs import enqueue
        enqueue(db, "feed", {"feed_id": identity})
    return {"ok": True}


@router.get("/entries")
def entries(feed_id: str = ""):
    with session() as db:
        query = select(FeedEntry).where(FeedEntry.state.in_(["pending", "review", "failed"]))
        if feed_id:
            query = query.where(FeedEntry.feed_id == feed_id)
        return [{"id": e.id, "feed_id": e.feed_id, "title": db.get(Resource, e.resource_id).title,
                 "state": e.state, "error": e.error, "work_id": e.work_id, "season": e.season, "episode": e.episode}
                for e in db.scalars(query.order_by(FeedEntry.created_at.desc()))]


def submit_entry(db, entry, policy):
    resource = db.get(Resource, entry.resource_id)
    work = db.get(Work, entry.work_id)
    library = db.get(Library, policy.get("library_id"))
    if not work or not work.confirmed or not library or library.kind != work.kind:
        raise ValueError("请确认作品和媒体库类型")
    if work.kind == "tv" and (entry.season is None or entry.episode is None):
        raise ValueError("请确认季集")
    from .media import episode_status
    if any(e["season"] == entry.season and e["number"] == entry.episode and e["state"] == "collected" for e in episode_status(db, work.id)):
        entry.state, entry.error = "collected", "已收录"
        return
    existing = db.scalar(select(DownloadTask).where(DownloadTask.resource_key == resource.key))
    if existing:
        entry.task_id, entry.state, entry.error = existing.id, "submitted", ""
        return
    task, _ = enqueue_download(db, DownloadInput(origin="subscription", work_id=work.id,
        library_id=library.id, downloader_id=policy["downloader_id"], title=resource.title, uri=resource.uri,
        season=entry.season, episode=entry.episode))
    entry.task_id, entry.state, entry.error = task.id, "submitted", ""


@router.post("/entries/{identity}/match")
def match(identity: str, data: dict = Body(...)):
    with session() as db:
        entry = db.get(FeedEntry, identity)
        if not entry or entry.state == "submitted":
            raise ValueError("条目不可修改")
        entry.work_id = data["work_id"]
        entry.season, entry.episode = int(data.get("season", 1)), int(data["episode"])
        if entry.season < 0 or entry.episode < 0:
            raise ValueError("季集编号无效")
        policy = get_setting(db, "rss_policy:" + entry.feed_id)
        submit_entry(db, entry, policy)
        resource = db.get(Resource, entry.resource_id)
        title = normalized_title(resource.parsed.get("title", ""))
        set_setting(db, f"rss_binding:{entry.feed_id}:{title}", {"work_id": entry.work_id, "season": entry.season})
    return {"ok": True}


async def process_feed(feed_id):
    from .providers import PROVIDERS, save_metadata
    with session() as db:
        policy = get_setting(db, "rss_policy:" + feed_id)
        feed = db.get(Feed, feed_id)
        if not policy.get("automatic") or not feed or not feed.enabled:
            return
        ids = list(db.scalars(select(FeedEntry.id).where(FeedEntry.feed_id == feed_id, FeedEntry.state.in_(["pending", "failed"]))))
    for identity in ids:
        try:
            with session() as db:
                entry = db.get(FeedEntry, identity)
                resource = db.get(Resource, entry.resource_id)
                parsed, name = resource.parsed, resource.title.casefold()
                include = [w.strip().casefold() for w in policy.get("include", "").split(",") if w.strip()]
                exclude = [w.strip().casefold() for w in policy.get("exclude", "").split(",") if w.strip()]
                if not all(w in name for w in include) or any(w in name for w in exclude):
                    entry.state, entry.error = "excluded", "不符合筛选条件"
                    continue
                title = normalized_title(parsed.get("title", ""))
                binding = get_setting(db, f"rss_binding:{feed_id}:{title}")
                kind = db.get(Library, policy["library_id"]).kind
                candidates = [w for w in db.scalars(select(Work).where(Work.confirmed.is_(True)))
                    if w.kind == kind and title and title in {normalized_title(w.title), normalized_title(w.original_title)}
                    and (not parsed.get("year") or parsed["year"] == w.year)]
                work_id = binding.get("work_id") or (candidates[0].id if len(candidates) == 1 else None)
                if not binding and len(candidates) > 1:
                    entry.state, entry.error = "review", "存在同名作品，请确认匹配"
                    continue
            if not work_id:
                # Use a single source at a time; never merge providers on name alone.
                for provider in ["bangumi", "tmdb"]:
                    try:
                        adapter = PROVIDERS[provider]()
                        results = await adapter.search(parsed.get("title", ""), kind)
                        exact = [r for r in results if title and title in {normalized_title(r.get("title", "")), normalized_title(r.get("original_title", ""))}
                            and (not parsed.get("year") or r.get("year") == parsed["year"])]
                        if len(exact) != 1:
                            continue
                        detail = await adapter.detail(exact[0]["external_id"], kind)
                        with session() as db:
                            work_id = save_metadata(db, detail, library_id=policy["library_id"], target_season=parsed.get("season", 1)).id
                        break
                    except Exception:
                        continue
            with session() as db:
                entry = db.get(FeedEntry, identity)
                policy = get_setting(db, "rss_policy:" + feed_id)
                if not policy.get("automatic") or not db.get(Feed, feed_id).enabled:
                    return
                if not work_id or (kind == "tv" and (parsed.get("episode") is None or parsed.get("episode_end"))):
                    entry.state, entry.error = "review", "请匹配作品和季集"
                    continue
                entry.work_id, entry.season, entry.episode = work_id, binding.get("season", parsed.get("season", 1)) if kind == "tv" else None, parsed.get("episode")
                if kind == "tv" and not db.scalar(select(Episode).where(Episode.work_id == work_id, Episode.season == entry.season, Episode.number == entry.episode)):
                    entry.state, entry.error = "review", "未确认该分集，请手动匹配"
                    continue
                submit_entry(db, entry, policy)
        except Exception as exc:
            with session() as db:
                entry = db.get(FeedEntry, identity)
                entry.state, entry.error = "failed", str(exc)
