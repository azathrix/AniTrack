from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app.db import session
from app.media import scan_library
from app.models import DownloadTask, ExternalIdentity, MediaFile, OrganizationPlan, Work
from app.providers import PROVIDERS
from app.matching import scan_hints, season_number


def create_library(client, environment, kind, paths):
    root = environment / "media" / "library"
    root.mkdir(exist_ok=True)
    for relative in paths:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"video-fixture")
    response = client.post("/api/v1/libraries", json={"name": "测试媒体库", "path": str(root), "kind": kind})
    assert response.status_code == 200
    return response.json()["id"], root


def provider(monkeypatch, candidates, seasons=(1, 2), error=None):
    remote = AsyncMock()
    remote.search.return_value = candidates
    async def detail(identity, kind):
        if error:
            raise error
        selected = next((item for item in candidates if item["external_id"] == str(identity)), candidates[0])
        return {**selected, "kind": kind, "external_ids": {"tmdb": str(identity)},
            "seasons": [{"number": number, "title": f"第 {number} 季"} for number in seasons] if kind == "tv" else [],
            "episodes": [{"season": number, "number": episode, "title": str(episode)} for number in seasons for episode in range(1, 4)] if kind == "tv" else []}
    remote.detail.side_effect = detail
    monkeypatch.setitem(PROVIDERS, "tmdb", lambda: remote)
    monkeypatch.setattr("app.media.probe", AsyncMock(return_value={}))
    return remote


def candidate(identity="100", title="Blue Sky", year=2026, kind="tv"):
    return {"provider": "tmdb", "external_id": identity, "title": title, "year": year, "kind": kind}


@pytest.mark.parametrize("folder, expected", [
    ("第一季 (2017) 全10集 4K (NF.WEB-DL.x265.10bit.SDR.DDP5.1.Atmos-SONiC)", 1),
    ("第二季（2019）全8集 4K", 2), ("第三季 (2020) 全8集 4K", 3),
    ("第１２季 1080p", 12), ("第二十三季", 23), ("第十季", 10),
    ("Dark Season 02 (2019) 2160p", 2), ("Dark.S03.1080p", 3), ("Season 02 - 1080p", 2),
    ("Specials", 0), ("Season 00", 0), ("全8集 4K", None),
    ("S01-S03", None), ("Season 1-3", None), ("第一季至第三季", None),
    ("第1-3季", None), ("第一季 第二季 合集", None), ("ABCS02", None),
])
def test_decorated_season_folders(folder, expected):
    assert season_number(folder) == expected


def test_scan_hints_uses_show_folder_not_season_year():
    root = Path("/media/tv")
    parsed = scan_hints(root / "暗黑/第二季 (2019) 全8集 4K/01.mkv", root, "tv")
    assert (parsed["title"], parsed["season"], parsed["episode"]) == ("暗黑", 2, 1)
    assert parsed.get("year") is None
    assert parsed["folder_key"] == str(root / "暗黑")
    explicit = scan_hints(root / "暗黑/第三季 (2020)/Dark S02E04.mkv", root, "tv")
    assert (explicit["season"], explicit["episode"]) == (2, 4)
    embedded = scan_hints(root / "Dark Season 02 (2019)/01.mkv", root, "tv")
    assert (embedded["title"], embedded["season"]) == ("Dark", 2)
    assert embedded.get("year") is None


async def test_decorated_multiseason_scan_and_readonly_path_repair(client, environment, monkeypatch):
    remote = provider(monkeypatch, [candidate(title="暗黑", year=2017)], seasons=(1, 2, 3))
    paths = [f"暗黑/第{season}季 ({year}) 全8集 4K/{episode:02d}.mkv"
        for season, year in [(1, 2017), (2, 2019), (3, 2020)] for episode in [1, 2]]
    library_id, root = create_library(client, environment, "tv", paths)
    await scan_library(library_id, lambda *_: None)
    files = client.get("/api/v1/files").json()
    assert remote.search.await_count == 1
    assert len({file["work_id"] for file in files}) == 1
    assert sorted((file["season"], file["episode"]) for file in files) == [(s, e) for s in [1, 2, 3] for e in [1, 2]]
    ids = [file["id"] for file in files]
    preview = client.post("/api/v1/organization/preview", json={"file_ids": ids}).json()
    assert all(entry["status"] == "ready" for entry in preview["entries"])
    assert len({entry["target"] for entry in preview["entries"]}) == 6
    # Older UI defaulted all seasons to 1 and marked them as manual. A rescan
    # must preserve that confirmation; explicit path suggestions can repair it.
    for identity in ids:
        assert client.put(f"/api/v1/files/{identity}", json={"season": 1}).status_code == 200
    await scan_library(library_id, lambda *_: None)
    assert {file["season"] for file in client.get("/api/v1/files").json()} == {1}
    response = client.post("/api/v1/files/path-mappings", json={"file_ids": ids})
    assert response.status_code == 200
    assert sorted((row["season"], row["episode"]) for row in response.json()) == [(s, e) for s in [1, 2, 3] for e in [1, 2]]
    assert {file["season"] for file in client.get("/api/v1/files").json()} == {1}
    assert len(list(root.rglob("*.mkv"))) == 6
    assert client.post("/api/v1/files/path-mappings", json={"file_ids": ["missing"]}).status_code == 400
    assert client.post("/api/v1/files/path-mappings", json={"file_ids": []}).status_code == 422


async def test_unchanged_scan_fills_missing_season_but_keeps_nfo_and_manual_mapping(client, environment, monkeypatch):
    provider(monkeypatch, [candidate()], seasons=(1, 2))
    library_id, root = create_library(client, environment, "tv", [
        "Blue Sky/第二季 (2020)/01.mkv", "Blue Sky/第二季 (2020)/02.mkv", "Blue Sky/第二季 (2020)/03.mkv"])
    (root / "Blue Sky/第二季 (2020)/02.nfo").write_text('<episodedetails><season>7</season><episode>9</episode></episodedetails>')
    await scan_library(library_id, lambda *_: None)
    with session() as db:
        for media in db.scalars(select(MediaFile)):
            if Path(media.path).name == "01.mkv":
                media.season = None
            if Path(media.path).name == "03.mkv":
                media.season, media.parsed = None, {**media.parsed, "manual_mapping": True}
    await scan_library(library_id, lambda *_: None)
    files = {Path(file["path"]).name: file for file in client.get("/api/v1/files").json()}
    assert files["01.mkv"]["season"] == 2
    assert (files["02.mkv"]["season"], files["02.mkv"]["episode"]) == (7, 9)
    assert files["03.mkv"]["season"] is None


async def test_scan_matches_once_per_work_and_preserves_seasons(client, environment, monkeypatch):
    remote = provider(monkeypatch, [candidate()])
    library_id, root = create_library(client, environment, "tv", [
        "Blue Sky/Season 01/Blue Sky - 01.mkv", "Blue Sky/Season 01/Blue Sky - 02.mkv",
        "Blue Sky/第二季/Blue Sky - 01.mkv", "Blue Sky/Specials/Blue Sky OVA 01.mkv"])
    result = await scan_library(library_id, lambda *_: None)
    assert result["automatically_matched"] == 1
    assert remote.search.await_count == remote.detail.await_count == 1
    files = client.get("/api/v1/files").json()
    assert len({file["work_id"] for file in files}) == 1
    assert sorted(file["season"] for file in files) == [0, 1, 1, 2]
    assert client.get("/api/v1/files?review=true").json() == []
    assert client.get("/api/v1/summary").json()["pending"] == 0
    assert client.get("/api/v1/organization").json() == []
    assert len(list(root.rglob("*.mkv"))) == 4 and not list(root.rglob("*.nfo"))
    await scan_library(library_id, lambda *_: None)
    assert remote.search.await_count == 1
    added = root / "Blue Sky" / "第二季" / "Blue Sky - 02.mkv"
    added.write_bytes(b"new-episode")
    await scan_library(library_id, lambda *_: None)
    assert remote.search.await_count == 1
    assert len({file["work_id"] for file in client.get("/api/v1/files").json()}) == 1


async def test_ambiguous_match_can_be_corrected_and_does_not_return(client, environment, monkeypatch):
    remote = provider(monkeypatch, [candidate("100", year=2020), candidate("101", year=2026)])
    library_id, _ = create_library(client, environment, "tv", ["Blue Sky S02E01.mkv"])
    await scan_library(library_id, lambda *_: None)
    files = client.get("/api/v1/files?review=true").json()
    assert len(files) == 1 and files[0]["attention_state"] == "unmatched"
    assert "同名" in files[0]["attention_reason"]
    assert remote.detail.await_count == 0
    corrected = client.post("/api/v1/metadata/import", json={"provider": "tmdb", "external_id": "101", "kind": "tv",
        "files": [{"id": files[0]["id"], "season": 7, "episode": 9}]})
    assert corrected.status_code == 200
    assert client.get("/api/v1/files?review=true").json() == []
    await scan_library(library_id, lambda *_: None)
    saved = client.get("/api/v1/files").json()[0]
    assert (saved["season"], saved["episode"]) == (7, 9)
    assert not saved["needs_attention"] and remote.search.await_count == 1
    with session() as db:
        assert db.scalar(select(ExternalIdentity.external_id)) == "101"


async def test_year_disambiguates_movies_without_moving_files(client, environment, monkeypatch):
    provider(monkeypatch, [candidate("100", year=2020, kind="movie"), candidate("101", year=2026, kind="movie")])
    library_id, root = create_library(client, environment, "movie", ["Blue Sky (2020).mkv", "Blue Sky (2026).mkv"])
    await scan_library(library_id, lambda *_: None)
    assert client.get("/api/v1/files?review=true").json() == []
    with session() as db:
        assert len(list(db.scalars(select(Work)))) == 2
        assert set(db.scalars(select(ExternalIdentity.external_id))) == {"100", "101"}
    assert (root / "Blue Sky (2020).mkv").exists()


async def test_explicit_directory_id_and_uncertain_absolute_season(client, environment, monkeypatch):
    remote = provider(monkeypatch, [candidate()])
    library_id, _ = create_library(client, environment, "tv", ["Blue Sky [tmdbid-100]/Blue Sky - 01.mkv"])
    await scan_library(library_id, lambda *_: None)
    assert remote.search.await_count == 0 and remote.detail.await_count == 1
    pending = client.get("/api/v1/files?review=true&status=unmapped").json()
    assert len(pending) == 1 and pending[0]["season"] is None
    assert client.get("/api/v1/summary").json()["pending"] == 1


async def test_single_season_maps_absolute_episode(client, environment, monkeypatch):
    provider(monkeypatch, [candidate()], seasons=(1,))
    library_id, _ = create_library(client, environment, "tv", ["Blue Sky - 02.mkv"])
    await scan_library(library_id, lambda *_: None)
    assert client.get("/api/v1/files").json()[0]["season"] == 1
    assert client.get("/api/v1/files?review=true").json() == []


async def test_network_failure_leaves_reviewable_file_and_scan_succeeds(client, environment, monkeypatch):
    provider(monkeypatch, [candidate()], error=httpx.ConnectError("offline"))
    library_id, root = create_library(client, environment, "tv", ["Blue Sky S01E01.mkv"])
    result = await scan_library(library_id, lambda *_: None)
    assert result["matching_errors"]
    files = client.get("/api/v1/files?review=true").json()
    assert len(files) == 1 and "无法连接" in files[0]["attention_reason"]
    assert Path(files[0]["path"]).parent == root


async def test_existing_nfo_and_archive_are_not_manual_todos(client, environment, monkeypatch):
    remote = provider(monkeypatch, [candidate(kind="movie")])
    library_id, root = create_library(client, environment, "movie", ["Blue Sky.mkv"])
    (root / "Blue Sky.nfo").write_text('<movie><title>Blue Sky</title><uniqueid type="tmdb">100</uniqueid></movie>')
    await scan_library(library_id, lambda *_: None)
    assert remote.search.await_count == remote.detail.await_count == 0
    assert client.get("/api/v1/files?review=true").json() == []
    file = client.get("/api/v1/files").json()[0]
    with session() as db:
        db.get(MediaFile, file["id"]).state = "organized"
        db.add(OrganizationPlan(entries=[{"file_id": file["id"], "status": "ready"}]))
    await scan_library(library_id, lambda *_: None)
    assert client.get("/api/v1/files?review=true&status=organized").json() == []


def test_completed_download_still_requires_archive_confirmation(client, media_fixture):
    f = media_fixture
    with session() as db:
        db.add(DownloadTask(resource_key="download-confirmation", title="下载作品", uri="magnet:test",
            state="awaiting_approval", library_id=f["library_id"], work_id=f["work_id"], details={"file_ids": [f["file_id"]]}))
    rows = client.get("/api/v1/files?review=true&status=matched").json()
    assert len(rows) == 1 and "下载已完成" in rows[0]["attention_reason"]
    assert client.get("/api/v1/summary").json()["pending"] == 1
