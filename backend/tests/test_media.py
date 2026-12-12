import copy
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.db import session
from app.media import bind_identity, episode_status, parse_name, scan_library
from app.models import MediaFile, OrganizationPlan, Work
from app.nfo import read_nfo, write_nfo
from app.organizer import execute_plan, make_plan
from app.paths import checked_path, digest, map_remote_path, safe_move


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


@pytest.mark.parametrize("after_unlink", [False, True])
@pytest.mark.parametrize("copy_fallback", [False, True])
async def test_restart_recovers_move_before_journal_commit(media_fixture, after_unlink, copy_fallback):
    f = media_fixture
    with session() as db:
        plan = make_plan(db, [f["file_id"]])
        identity, target = plan.id, Path(plan.entries[0]["target"])
    original = Path.unlink
    def crash_after_move(path, *args, **kwargs):
        if path == f["source"]:
            if after_unlink:
                original(path, *args, **kwargs)
            raise SystemExit("power loss")
        return original(path, *args, **kwargs)
    original_link = os.link
    def link(*args, **kwargs):
        if copy_fallback:
            raise OSError("no hardlink")
        return original_link(*args, **kwargs)
    with patch("pathlib.Path.unlink", crash_after_move), patch("app.paths.os.link", side_effect=link), pytest.raises(SystemExit):
        await execute_plan(identity, lambda *_: None)
    assert target.exists() and f["source"].exists() != after_unlink
    with session() as db:
        operation = db.get(OrganizationPlan, identity).entries[0]["operations"][0]
        assert not operation["done"]
        assert bool(operation.get("digest")) == copy_fallback
    await execute_plan(identity, lambda *_: None)
    with session() as db:
        assert db.get(OrganizationPlan, identity).state == "completed"
        assert Path(db.get(MediaFile, f["file_id"]).path).exists()


async def test_same_filesystem_organize_does_not_read_video_for_hash(media_fixture):
    with session() as db:
        identity = make_plan(db, [media_fixture["file_id"]]).id
    reports = []
    with patch("app.organizer.digest", side_effect=AssertionError("unnecessary full read")), \
            patch("app.paths.digest", side_effect=AssertionError("unnecessary full read")):
        await execute_plan(identity, lambda amount, message: reports.append(message))
    assert any("移动文件" in message for message in reports)
    with session() as db:
        assert db.get(OrganizationPlan, identity).state == "completed"


async def test_legacy_hash_journal_still_recovers(media_fixture):
    f = media_fixture
    with session() as db:
        plan = make_plan(db, [f["file_id"]])
        identity = plan.id
        entries = copy.deepcopy(plan.entries)
        operation = entries[0]["operations"][0]
        operation["digest"] = digest(f["source"])
        target = Path(operation["target"])
        plan.entries = entries
    target.parent.mkdir(parents=True)
    f["source"].rename(target)
    await execute_plan(identity, lambda *_: None)
    assert target.exists()
    with session() as db:
        assert db.get(OrganizationPlan, identity).state == "completed"


async def test_new_target_with_identical_contents_is_not_taken_over(media_fixture):
    f = media_fixture
    with session() as db:
        plan = make_plan(db, [f["file_id"]])
        identity, target = plan.id, Path(plan.entries[0]["target"])
    target.parent.mkdir(parents=True)
    target.write_bytes(f["source"].read_bytes())
    with pytest.raises(FileExistsError):
        await execute_plan(identity, lambda *_: None)
    assert f["source"].exists() and target.exists()


async def test_copy_progress_is_visible_on_active_file(client, media_fixture):
    from app.jobs import enqueue, run_job
    with session() as db:
        plan = make_plan(db, [media_fixture["file_id"]])
        identity = enqueue(db, "organize", {"plan_id": plan.id}).id
    phases = set()
    original = digest
    def inspect_digest(path, report=None):
        result = original(path, report)
        rows = client.get("/api/v1/files?review=true").json()
        active = next(row for row in rows if row["id"] == media_fixture["file_id"])
        activity = active["organization_activity"]
        phases.add(activity["phase"])
        assert active["attention_state"] == "running"
        assert activity["completed_bytes"] == activity["total_bytes"] == path.stat().st_size
        return result
    with patch("app.paths.os.link", side_effect=OSError("no hardlink")), patch("app.paths.digest", side_effect=inspect_digest):
        await run_job(identity)
    assert phases == {"校验源文件", "校验目标文件"}
    assert client.get("/api/v1/files?review=true").json() == []


async def test_recovery_does_not_delete_replaced_source(media_fixture):
    from app.paths import file_identity
    f = media_fixture
    with session() as db:
        plan = make_plan(db, [f["file_id"]])
        identity = plan.id
        entries = copy.deepcopy(plan.entries)
        operation = entries[0]["operations"][0]
        operation["identity"] = file_identity(f["source"])
        target = Path(operation["target"])
        plan.entries = entries
    target.parent.mkdir(parents=True)
    os.link(f["source"], target)
    f["source"].unlink()
    f["source"].write_bytes(b"a new file at the same path")
    with pytest.raises(ValueError, match="已被替换"):
        await execute_plan(identity, lambda *_: None)
    assert f["source"].read_bytes() == b"a new file at the same path"
    assert target.read_bytes() == b"test-video-data" * 100


def test_copy_checkpoints_before_publish_and_reports_bytes(media_fixture):
    source = media_fixture["source"]
    target = media_fixture["destination"] / "copy.mkv"
    expected_hash, size = digest(source), source.stat().st_size
    progress = []
    def verified(value):
        assert value == expected_hash and source.exists() and not target.exists()
        raise RuntimeError("journal write failed")
    with patch("app.paths.os.link", side_effect=OSError("no hardlink")), pytest.raises(RuntimeError, match="journal"):
        safe_move(source, target, size, source.stat().st_mtime,
            report=lambda *args: progress.append(args), on_verified=verified)
    assert ("复制文件", size, size) in progress
    assert ("校验源文件", size, size) in progress
    assert ("校验目标文件", size, size) in progress
    assert source.exists() and not target.exists()
    assert not list(target.parent.glob("*.anitrick-part"))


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
