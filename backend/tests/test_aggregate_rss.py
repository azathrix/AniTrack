import pytest
from sqlalchemy import select
from app import db
from app.models import Downloader, Feed, FeedEntry, Resource, DownloadTask
from app.rss import process_feed


@pytest.mark.asyncio
async def test_first_snapshot_downloads_and_retains_dedup(client, media_fixture):
    with db.session() as session:
        downloader = Downloader(name="test", kind="qbittorrent", url="http://localhost:1234")
        feed = Feed(name="聚合", url="https://example.com/feed.xml")
        session.add_all([downloader, feed])
        session.flush()
        resource = Resource(key="fixture-resource", feed_id=feed.id, title="测试番剧 S01E02", uri="magnet:?xt=urn:btih:" + "a" * 40,
                            parsed={"title": "测试番剧", "season": 1, "episode": 2})
        session.add(resource)
        session.flush()
        entry = FeedEntry(feed_id=feed.id, resource_id=resource.id)
        session.add(entry)
        session.flush()
        feed_id, entry_id = feed.id, entry.id
        db.set_setting(session, "rss_policy:" + feed.id, {"automatic": True, "library_id": media_fixture["library_id"], "downloader_id": downloader.id})
    await process_feed(feed_id)
    with db.session() as session:
        entry = session.get(FeedEntry, entry_id)
        assert entry.state == "submitted", entry.error
        task = session.get(DownloadTask, entry.task_id)
        task.state, task.cleaned_at = "archived", "2026-10-10T00:00:00+00:00"
    await process_feed(feed_id)
    with db.session() as session:
        assert len(list(session.scalars(select(DownloadTask)))) == 1


@pytest.mark.asyncio
async def test_legacy_feed_does_not_enable_automatic_download(client):
    with db.session() as session:
        feed = Feed(name="旧 RSS", url="https://example.com/legacy.xml")
        session.add(feed)
        session.flush()
        identity = feed.id
    await process_feed(identity)
    assert client.get("/api/v1/rss/feeds").json()[0].get("automatic") is None
