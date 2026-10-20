from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from sqlalchemy import select

from app.db import get_setting, session, set_setting
from app.models import DownloadTask, Episode, Job, MediaFile, Season, Work
from app.transfers import dispatch_download


@pytest.fixture
def source(client, environment, monkeypatch):
    async def detail(identity, kind="movie"):
        return {"provider": "tmdb", "external_id": identity, "external_ids": {"tmdb": identity},
            "kind": kind, "title": "同名作品", "year": 2026, "seasons": [], "episodes": []}
    monkeypatch.setattr("app.providers.TMDB.detail", AsyncMock(side_effect=detail))
    (environment / "media" / "movies").mkdir()
    library = client.post("/api/v1/libraries", json={"name": "电影", "path": str(environment / "media" / "movies"), "kind": "movie"}).json()
    rule = client.post("/api/v1/rules", json={"document": {"provider": "maccms", "name": "影视", "baseURL": "https://vod.test/api"}}).json()
    return {"rule_id": rule["id"], "source": "https://vod.test/api?ids=1", "library_id": library["id"], "kind": "movie", "external_id": "101"}


def movie_response(url="https://cdn.test/film.mp4?old=1", playlist=None):
    return httpx.Response(200, json={"list": [{"vod_id": 1, "vod_play_from": "高清", "vod_play_url": playlist or f"正片${url}#预告$https://cdn.test/trailer.mp4"}]})


def collect(client, source):
    response = client.post("/api/v1/resources/collect", json=source)
    assert response.status_code == 200, response.text
    return response.json()


def preview(client, work):
    response = client.post("/api/v1/completion/preview", json=work["website_bindings"]["1"])
    assert response.status_code == 200, response.text
    return response.json()


@respx.mock
def test_collect_only_idempotent_and_source_lookup(client, source):
    respx.get("https://vod.test/api").mock(return_value=movie_response())
    work = collect(client, source)
    assert work["kind"] == "movie" and work["library_id"] == source["library_id"]
    with session() as db:
        db.get(Work, work["id"]).title = "人工名称"
        key = "website_bindings:" + work["id"]
        saved = get_setting(db, key)
        set_setting(db, key, {"1": {**saved["1"], "episode_offset": -12, "mappings": {"13": 1}}})
    assert collect(client, source)["title"] == "人工名称"
    assert client.get("/api/v1/resources/binding", params={"rule_id": source["rule_id"], "source": source["source"] + "&ac=detail"}).json()["work_id"] == work["id"]
    with session() as db:
        assert len(list(db.scalars(select(Work)))) == 1
        assert not db.scalar(select(DownloadTask))
        assert not db.scalar(select(Season)) and not db.scalar(select(Episode))
        assert get_setting(db, "website_bindings:" + work["id"])["1"]["source"] == source["source"]
        assert get_setting(db, "website_bindings:" + work["id"])["1"]["mappings"] == {"13": 1}
        assert get_setting(db, "website_bindings:" + work["id"])["1"]["episode_offset"] == -12
    binding = work["website_bindings"]["1"]
    assert client.post("/api/v1/subscriptions", json={"kind": "kazumi", "work_id": work["id"], "library_id": source["library_id"],
        "binding": {k: v for k, v in binding.items() if k not in {"work_id", "library_id", "season"}}}).status_code == 400
    # Same title is not sufficient to merge a different identity or overwrite its source.
    assert client.post("/api/v1/resources/collect", json={**source, "external_id": "102"}).status_code == 400


@respx.mock
def test_collection_failure_leaves_no_work(client, source):
    respx.get("https://vod.test/api").mock(return_value=httpx.Response(200, json={"list": []}))
    assert client.post("/api/v1/resources/collect", json=source).status_code == 400
    assert client.post("/api/v1/resources/collect", json={**source, "kind": "tv"}).status_code == 400
    assert client.post("/api/v1/resources/collect", json={**source, "external_id": ""}).status_code == 400
    with session() as db:
        assert not db.scalar(select(Work))


@respx.mock
def test_movie_preview_submit_dedupe_and_collected_file(client, source, environment):
    respx.get("https://vod.test/api").mock(return_value=movie_response())
    work = collect(client, source)
    result = preview(client, work)
    assert [e["state"] for e in result["entries"]] == ["missing", "unmapped"]
    assert result["entries"][0]["episode"] is None
    submit = {"preview_id": result["preview_id"], "selected_ids": ["0"]}
    task = client.post("/api/v1/completion/submit", json=submit).json()
    assert task["added"] == 1
    assert client.post("/api/v1/completion/submit", json=submit).json()["added"] == 0
    with session() as db:
        download = db.get(DownloadTask, task["task_ids"][0])
        assert download.episode is None and download.season is None
        assert download.details["auto_organize"] and download.details["builtin"]
        assert download.details["source_selection"]["source"] == source["source"]
        assert not db.scalar(select(Season)) and not db.scalar(select(Episode))
        download.state, download.cleaned_at = "failed", "2026-01-01T00:00:00+00:00"
        db.scalar(select(Job).where(Job.kind == "download")).state = "failed"
    retry_preview = preview(client, work)
    assert retry_preview["entries"][0]["state"] == "missing"
    recovered = client.post("/api/v1/completion/submit",
        json={"preview_id": retry_preview["preview_id"], "selected_ids": ["0"]}).json()
    assert recovered["added"] == 1 and recovered["task_ids"] == task["task_ids"]
    with session() as db:
        assert db.get(DownloadTask, task["task_ids"][0]).cleaned_at is None
        assert len(list(db.scalars(select(DownloadTask)))) == 1
    # Existing local movies with no season/episode must block a second download.
    with session() as db:
        db.add(MediaFile(path=str(environment / "media" / "existing.mp4"), work_id=work["id"], library_id=source["library_id"], state="matched"))
    assert preview(client, work)["entries"][0]["state"] == "collected"


@respx.mock
async def test_movie_download_resolves_current_source_url(client, source, monkeypatch):
    endpoint = respx.get("https://vod.test/api").mock(return_value=movie_response())
    work = collect(client, source)
    result = preview(client, work)
    task = client.post("/api/v1/completion/submit", json={"preview_id": result["preview_id"], "selected_ids": ["0"]}).json()["task_ids"][0]
    endpoint.mock(return_value=movie_response("https://cdn.test/film.mp4?fresh=2"))
    download = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr("app.transfers.download_http", download)
    await dispatch_download(task, lambda *args: None)
    assert download.call_args.args[1] == "https://cdn.test/film.mp4?fresh=2"
    endpoint.mock(return_value=movie_response(playlist="其他版本$https://cdn.test/changed.mp4"))
    with pytest.raises(ValueError, match="条目已变化"):
        await dispatch_download(task, lambda *args: None)


@respx.mock
def test_ambiguous_movie_parts_are_not_guessed(client, source):
    respx.get("https://vod.test/api").mock(return_value=movie_response(playlist="上部$https://cdn.test/a.mp4#下部$https://cdn.test/b.mp4"))
    result = preview(client, collect(client, source))
    assert all(e["state"] == "unmapped" for e in result["entries"])
    assert client.post("/api/v1/completion/submit", json={"preview_id": result["preview_id"], "selected_ids": ["0"]}).json()["added"] == 0


@respx.mock
def test_movie_variants_require_one_selection(client, source):
    respx.get("https://vod.test/api").mock(return_value=movie_response(playlist="HD国语$https://cdn.test/a.mp4#HD粤语$https://cdn.test/b.mp4"))
    result = preview(client, collect(client, source))
    assert [e["state"] for e in result["entries"]] == ["missing", "missing"]
    assert client.post("/api/v1/completion/submit", json={"preview_id": result["preview_id"], "selected_ids": ["0", "1"]}).status_code == 400
    assert client.post("/api/v1/completion/submit", json={"preview_id": result["preview_id"], "selected_ids": ["1"]}).json()["added"] == 1
