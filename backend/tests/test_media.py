from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.db import session
from app.media import bind_identity, episode_status, parse_name, scan_library
from app.models import MediaFile, OrganizationPlan, Work
from app.nfo import read_nfo, write_nfo
from app.organizer import execute_plan, make_plan
from app.paths import checked_path, map_remote_path, safe_move


@pytest.mark.parametrize("name,season,episode", [
    ("Show.S02E03.1080p.mkv", 2, 3), ("动画 第12话.mp4", None, 12),
    ("[Group] 番劇 - 07 [1080p].mkv", None, 7), ("作品 OVA 01.mkv", 0, 1),
    ("Series.S01E01-E02.mkv", 1, 1), ("日本語.S03E11.mkv", 3, 11),
])
def test_parse_episode(name, season, episode):
    data = parse_name(name)
    assert data["episode"] == episode
    if season is not None:
        assert data["season"] == season


def test_path_escape(client, environment):
    with pytest.raises(ValueError):
        checked_path(environment / "outside.txt")
    with pytest.raises(ValueError):
        checked_path(environment / "media" / ".." / "outside.txt")
    path = map_remote_path("/downloads/show/01.mkv", [{"remote": "/downloads", "local": str(environment / "media")}])
    assert path == environment / "media" / "show" / "01.mkv"
    with pytest.raises(ValueError):
        map_remote_path("/downloadsevil/01.mkv", [{"remote": "/downloads", "local": str(environment / "media")}])


def test_nfo_merge_preserves_unknown_fields(tmp_path):
    file = tmp_path / "episode.nfo"
    file.write_text('<episodedetails><title>old</title><customtag>keep</customtag><uniqueid type="tvdb">88</uniqueid></episodedetails>')
    write_nfo(file, "episodedetails", {"title": "新标题", "season": 2, "episode": 3}, {"tmdb": "42"})
    assert read_nfo(file)["title"] == "新标题"
    assert read_nfo(file)["ids"] == {"tvdb": "88", "tmdb": "42"}
    assert "<customtag>keep</customtag>" in file.read_text(encoding="utf-8")
    assert not list(tmp_path.glob("*.bak"))


def test_xml_external_entity_is_rejected(tmp_path):
    file = tmp_path / "bad.nfo"
    file.write_text('<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><movie><title>&xxe;</title></movie>')
    with pytest.raises(Exception):
        read_nfo(file)


async def test_organize_jellyfin_and_idempotency(media_fixture):
    f = media_fixture
    with session() as db:
        plan = make_plan(db, [f["file_id"]])
        assert plan.entries[0]["status"] == "ready"
        identity, target = plan.id, Path(plan.entries[0]["target"])
    await execute_plan(identity, lambda *_: None)
    assert target.exists() and not f["source"].exists()
    assert target.with_suffix(".zh.ass").exists()
    assert read_nfo(target.parent.parent / "tvshow.nfo")["ids"]["tmdb"] == "123"
    assert read_nfo(target.with_suffix(".nfo"))["ids"]["tmdb"] == "456"
    assert read_nfo(target.with_suffix(".nfo"))["title"] == "相遇"
    await execute_plan(identity, lambda *_: None)
    assert len(list(f["destination"].rglob("*.mkv"))) == 1


@pytest.mark.parametrize("kind", ["movie", "tv"])
async def test_pending_queue_removes_only_successful_archives(client, media_fixture, kind):
    from app.models import Library
    f = media_fixture
    with session() as db:
        media = db.get(MediaFile, f["file_id"])
        db.get(Work, f["work_id"]).kind = kind
        db.get(Library, f["library_id"]).kind = kind
        if kind == "movie":
            media.season = media.episode = None
    assert client.get("/api/v1/files?status=pending").json() == []
    plan = client.post("/api/v1/organization/preview", json={"file_ids": [f["file_id"]]}).json()
    pending = client.get("/api/v1/files?status=pending").json()
    assert [entry["id"] for entry in pending] == [f["file_id"]]
    assert pending[0]["kind"] == kind
    await execute_plan(plan["id"], lambda *_: None)
    assert client.get("/api/v1/files?status=pending").json() == []
    archived = client.get("/api/v1/files?status=organized").json()
    assert len(archived) == 1 and archived[0]["id"] == f["file_id"]
    assert Path(archived[0]["path"]).with_suffix(".nfo").is_file()
    if kind == "movie":
        assert archived[0]["season"] is None and archived[0]["episode"] is None
    # Artwork can fail after the video move: unfinished work must stay actionable.
    with session() as db:
        db.get(MediaFile, f["file_id"]).error = "海报下载失败"
        db.add(OrganizationPlan(entries=[{"file_id": f["file_id"], "status": "failed", "error": "海报下载失败"}], state="failed"))
    failed = client.get("/api/v1/files?status=pending").json()
    assert len(failed) == 1 and failed[0]["issue"] == "failed"


async def test_organize_rejects_changed_file(media_fixture):
    with session() as db:
        plan = make_plan(db, [media_fixture["file_id"]])
        identity = plan.id
    media_fixture["source"].write_bytes(b"changed-content")
    with pytest.raises(ValueError, match="变化"):
        await execute_plan(identity, lambda *_: None)
    assert media_fixture["source"].exists()


async def test_restart_recovers_move_before_journal_commit(media_fixture):
    f = media_fixture
    with session() as db:
        plan = make_plan(db, [f["file_id"]])
        identity = plan.id
    from app.organizer import _save
    original = _save
    calls = 0
    def crash_after_move(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise SystemExit("power loss")
        return original(*args)
    with patch("app.organizer._save", side_effect=crash_after_move), pytest.raises(SystemExit):
        await execute_plan(identity, lambda *_: None)
    await execute_plan(identity, lambda *_: None)
    with session() as db:
        assert db.get(OrganizationPlan, identity).state == "completed"
        assert Path(db.get(MediaFile, f["file_id"]).path).exists()


def test_existing_target_never_overwritten(media_fixture):
    f = media_fixture
    with session() as db:
        first = make_plan(db, [f["file_id"]])
        target = Path(first.entries[0]["target"])
        target.parent.mkdir(parents=True)
        target.write_bytes(b"existing-different-video")
        plan = make_plan(db, [f["file_id"]])
        assert plan.entries[0]["status"] == "conflict"
    assert target.read_bytes() == b"existing-different-video"
    assert f["source"].exists()


def test_cross_filesystem_checksum_failure_preserves_source(media_fixture):
    source = media_fixture["source"]
    target = media_fixture["destination"] / "copy.mkv"
    with patch("app.paths.os.link", side_effect=OSError("no hardlink")), patch("app.paths.digest", side_effect=["a", "b"]):
        with pytest.raises(ValueError, match="校验失败"):
            safe_move(source, target, source.stat().st_size, source.stat().st_mtime)
    assert source.exists() and not target.exists()


def test_insufficient_space_preserves_source(media_fixture):
    source = media_fixture["source"]
    from collections import namedtuple
    usage = namedtuple("Usage", "free")
    with patch("app.paths.os.link", side_effect=OSError("no hardlink")), patch("app.paths.shutil.disk_usage", return_value=usage(0)):
        with pytest.raises(ValueError, match="空间不足"):
            safe_move(source, media_fixture["destination"] / "copy.mkv", source.stat().st_size, source.stat().st_mtime)
    assert source.exists()


def test_missing_episodes_and_manual_identity(media_fixture):
    with session() as db:
        statuses = {e["number"]: e["state"] for e in episode_status(db, media_fixture["work_id"])}
        assert statuses == {1: "collected", 2: "missing", 3: "unaired", 4: "unknown"}
        work = db.get(Work, media_fixture["work_id"])
        with pytest.raises(ValueError):
            bind_identity(db, work, "imdb", "123")


async def test_scan_keeps_manual_mapping(media_fixture):
    f = media_fixture
    with session() as db:
        plan = make_plan(db, [f["file_id"]])
        identity = plan.id
    await execute_plan(identity, lambda *_: None)
    with session() as db:
        media = db.get(MediaFile, f["file_id"])
        media.season, media.episode = 7, 8
    await scan_library(f["library_id"], lambda *_: None)
    with session() as db:
        media = db.get(MediaFile, f["file_id"])
        assert (media.season, media.episode) == (7, 8)
        assert len(list(db.scalars(select(MediaFile)))) == 1
