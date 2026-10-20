import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import db
from app.models import DownloadTask, Downloader, EpisodeMapping, Subscription
from app.schemas import DownloadInput, WebsiteInput
from app.transfers import apply_file_selection, download_http, enqueue_download
from app.websites import check_website, website_snapshot
from test_discovery_workflows import chapters, website_fixture


def test_v1_migration_backs_up_and_preserves_subscriptions(environment):
    from app.migrations import schema_v1 as old
    config = environment / "config"
    config.mkdir()
    path = config / "anitrick.db"
    url = f"sqlite:///{path.as_posix()}"
    migration = Config()
    migration.set_main_option("script_location", str(Path(__file__).parents[1] / "app" / "migrations"))
    migration.set_main_option("sqlalchemy.url", url)
    command.upgrade(migration, "0001")
    engine = create_engine(url)
    with Session(engine) as session:
        library = old.Library(name="保留库", path=str(environment / "media"))
        work = old.Work(title="原作品", confirmed=True)
        downloader = old.Downloader(name="原下载器", kind="qbittorrent", url="http://nas")
        session.add_all([library, work, downloader])
        session.flush()
        common = dict(work_id=work.id, library_id=library.id, downloader_id=downloader.id, interval_minutes=77)
        rss = old.Subscription(**common, filters={"include": ["字幕组"]})
        site = old.Subscription(**common, filters={"kazumi": {"rule_id": "rule", "source": "https://site/show", "road": 0}})
        session.add_all([rss, site])
        session.commit()
        rss_id, site_id, downloader_id = rss.id, site.id, downloader.id
    engine.dispose()
    db.init_db()
    with db.session() as session:
        rss, site = session.get(Subscription, rss_id), session.get(Subscription, site_id)
        assert rss.kind == "rss" and rss.downloader_id == downloader_id and rss.filters == {"include": ["字幕组"]}
        assert site.kind == "kazumi" and site.downloader_id is None and site.baseline is None
        assert site.binding["source"] == "https://site/show" and site.interval_minutes == 77 and site.schedule_kind == "interval"
    backups = list((config / "backups").glob("*.db"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as connection:
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone() == ("0001",)
        assert connection.execute("SELECT count(*) FROM subscriptions").fetchone() == (2,)


async def test_legacy_first_check_only_sets_baseline_and_mapping_survives(client, media_fixture):
    data = website_fixture(media_fixture)
    with db.session() as session:
        item = Subscription(kind="kazumi", work_id=data["work_id"], library_id=data["library_id"],
            binding={k: v for k, v in data.items() if k not in {"work_id", "library_id", "season"}})
        session.add(item)
        session.add(EpisodeMapping(work_id=data["work_id"], source="kazumi:" + data["rule_id"],
            source_episode="title:终章", season=1, episode=9))
        session.flush()
        identity = item.id
    snapshot = chapters(3, 2, 1)
    snapshot[0]["episodes"].append({"title": "终章", "url": "https://site.test/end"})
    with patch("app.resources.KazumiProvider.chapters", new=AsyncMock(return_value=snapshot)):
        mapped = await website_snapshot(WebsiteInput(**data))
        assert mapped["entries"][-1]["episode"] == 9 and mapped["entries"][-1]["state"] == "missing"
        assert (await check_website(identity))["baseline_initialized"]
    with db.session() as session:
        assert session.get(Subscription, identity).baseline == 9
        assert not session.scalar(select(DownloadTask))


async def test_selection_failure_never_resumes_and_completed_files_are_readonly(client):
    remote = AsyncMock()
    remote.files.return_value = [{"name": "wrong.mkv", "size": 10, "index": 1, "selected": True}]
    with pytest.raises(ValueError, match="保持暂停"):
        await apply_file_selection(remote, "id", {"selected_paths": [{"path": "wanted.mkv", "size": 10}]})
    remote.action.assert_not_awaited()
    remote.files.return_value = [{"name": "wanted.mkv", "size": 10, "index": 1, "selected": False}]
    with pytest.raises(ValueError, match="保持暂停"):
        await apply_file_selection(remote, "id", {"selected_paths": [{"path": "wanted.mkv", "size": 10}]})
    assert all(call.args[1] != "resume" for call in remote.action.call_args_list)
    with db.session() as session:
        downloader = Downloader(name="test", kind="qbittorrent", url="http://nas")
        session.add(downloader)
        session.flush()
        identity = downloader.id
    remote.__aenter__.return_value = remote
    remote.tasks.return_value = [{"id": "finished", "complete": True, "state": "completed"}]
    with patch("app.main.adapter", return_value=remote):
        response = client.post(f"/api/v1/downloaders/{identity}/tasks/finished/select", json={"indices": [1]})
    assert response.status_code == 400 and "只读" in response.text


def test_failed_website_task_blocks_new_rss_resource(client, media_fixture):
    with db.session() as session:
        downloader = Downloader(name="qB", kind="qbittorrent", url="http://nas")
        session.add(downloader)
        session.flush()
        original = DownloadTask(work_id=media_fixture["work_id"], season=1, episode=2,
            title="网站失败记录", uri="https://site/play/2", resource_key="original", state="failed", episode_key=None)
        session.add(original)
        session.flush()
        task, created = enqueue_download(session, DownloadInput(origin="subscription", downloader_id=downloader.id,
            work_id=media_fixture["work_id"], season=1, episode=2, uri="magnet:?xt=urn:btih:another-source"))
        assert not created and task.id == original.id


@respx.mock
async def test_http_invalid_media_never_becomes_final_file(client, environment):
    from app.db import set_setting
    with db.session() as session:
        set_setting(session, "storage", {"download_path": str(environment / "media")})
        task = DownloadTask(uri="https://cdn/video.mp4", title="test", resource_key="invalid")
        session.add(task)
        session.flush()
        identity = task.id
    respx.get("https://cdn/video.mp4").mock(return_value=httpx.Response(200, content=b"NOT VIDEO"))
    with patch("app.transfers.shutil.which", return_value="ffprobe"), patch("app.transfers.probe", new=AsyncMock(return_value={})):
        with pytest.raises(ValueError, match="下载结果未通过媒体检查，临时文件保留"):
            await download_http(identity, "https://cdn/video.mp4", {}, lambda *_: None)
    assert not (environment / "media" / f"{identity}.mp4").exists()
    with db.session() as session:
        assert not session.get(DownloadTask, identity).details.get("file_ids")


async def test_paused_completed_tasks_normalize_for_all_downloaders(client):
    from app.downloaders import adapter
    from test_integrations import make_downloader
    qb = adapter(make_downloader("qbittorrent"))
    qb.request = AsyncMock(return_value=[{"hash": "done", "name": "done", "state": "stoppedUP", "progress": 1}])
    assert (await qb.tasks())[0]["state"] == "completed"
    transmission = adapter(make_downloader("transmission"))
    transmission.modern = False
    transmission.rpc = AsyncMock(return_value={"torrents": [{"hashString": "done", "name": "done", "status": 0, "percentDone": 1}]})
    assert (await transmission.tasks())[0]["state"] == "completed"
    aria = adapter(make_downloader("aria2"))
    aria.rpc = AsyncMock(side_effect=[[], [{"gid": "done", "status": "paused", "totalLength": "100", "completedLength": "100", "files": []}], []])
    assert (await aria.tasks())[0]["state"] == "completed"


@respx.mock
def test_direct_torrent_link_only_creates_preview(client):
    from test_discovery_workflows import torrent_content
    respx.get("https://source.test/download?id=1").mock(return_value=httpx.Response(200, content=torrent_content()))
    result = client.post("/api/v1/downloads/torrent/preview", json={"url": "https://source.test/download?id=1"})
    assert result.status_code == 200 and len(result.json()["files"]) == 3
    with db.session() as session:
        assert not session.scalar(select(DownloadTask))


async def test_metadata_refresh_updates_provisional_nfo_without_moving(client, media_fixture):
    from app.models import Episode, MediaFile
    from app.websites import refresh_pending_metadata
    source = media_fixture["source"]
    nfo = source.with_suffix(".nfo")
    nfo.write_text('<episodedetails><custom>KEEP</custom><title>待补齐</title></episodedetails>', encoding="utf-8")
    with db.session() as session:
        episode = session.scalar(select(Episode).where(Episode.work_id == media_fixture["work_id"], Episode.number == 1))
        episode.source_info = {"provisional": True, "url": "https://site/play/1"}
        session.get(MediaFile, media_fixture["file_id"]).state = "organized"
    metadata = {"title": "测试番剧", "kind": "tv", "external_ids": {"tmdb": "123"},
        "episodes": [{"season": 1, "number": 1, "title": "正式标题", "air_date": "2026-01-01", "external_ids": {"tmdb": "456"}}]}
    with patch("app.providers.TMDB.detail", new=AsyncMock(return_value=metadata)):
        assert (await refresh_pending_metadata(media_fixture["work_id"]))["updated"] == 1
    assert source.exists() and "正式标题" in nfo.read_text(encoding="utf-8") and "KEEP" in nfo.read_text(encoding="utf-8")
    with db.session() as session:
        episode = session.scalar(select(Episode).where(Episode.work_id == media_fixture["work_id"], Episode.number == 1))
        assert not episode.source_info["provisional"] and episode.source_info["url"] == "https://site/play/1"


async def test_unknown_snapshot_cannot_create_follow_and_line_identity_change_blocks(client, media_fixture):
    data = website_fixture(media_fixture)
    body = {"kind": "kazumi", "work_id": data["work_id"], "library_id": data["library_id"],
        "binding": {k: v for k, v in data.items() if k not in {"work_id", "library_id", "season"}}}
    unknown = [{"name": "主线", "episodes": [{"title": "预告", "url": "https://site/pv"}]}]
    with patch("app.resources.KazumiProvider.chapters", new=AsyncMock(return_value=unknown)):
        assert client.post("/api/v1/subscriptions", json=body).status_code == 400
    snapshot = AsyncMock(return_value=chapters(1, 2))
    with patch("app.resources.KazumiProvider.chapters", new=snapshot):
        item = client.post("/api/v1/subscriptions", json=body).json()
        changed = chapters(1, 2, 3)
        for entry in changed[0]["episodes"]:
            entry["url"] += "-new-line"
        snapshot.return_value = changed
        with pytest.raises(ValueError, match="重新绑定"):
            await check_website(item["id"])
    with db.session() as session:
        assert not session.scalar(select(DownloadTask))
