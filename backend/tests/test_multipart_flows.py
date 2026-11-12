from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.db import session, set_setting
from app.identities import grouping_matches
from app.models import DownloadTask, Episode, MediaFile, Rule, Subscription, WatchProgress, Work
from app.providers import PROVIDERS, save_metadata
from app.schemas import WebsiteInput
from app.source_library import save_website_source, website_sources
from app.websites import check_website


def subject(identity, count=12):
    return {"provider": "bangumi", "external_id": str(identity), "external_ids": {"bangumi": str(identity)},
        "kind": "tv", "title": "分部作品", "year": 2026, "related": [], "episode_count": count,
        "source_episodes": [{"id": f"{identity}-{n}", "number": n, "type": 0, "title": f"第 {n} 集",
            "air_date": "2020-01-01"} for n in range(1, count + 1)]}


@pytest.fixture
def multipart(client, media_fixture, monkeypatch):
    with session() as db:
        work = save_metadata(db, {**subject(100), "episode_count": 0}, library_id=media_fixture["library_id"], target_season=1)
        rule = Rule(name="分部来源", document={"name": "分部来源", "provider": "maccms", "baseURL": "https://source.test/api"})
        db.add(rule)
        db.flush()
        data = {"rule_id": rule.id, "source": "https://source.test/api?ids=upper", "work_id": work.id,
            "library_id": media_fixture["library_id"], "kind": "tv", "provider": "bangumi", "external_id": "100", "season": 1}
    remote = AsyncMock()
    remote.detail.side_effect = lambda identity, kind: {**subject(identity), "episode_count": 0}
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    counts = {"upper": 1, "lower": 1}
    async def chapters(self, source):
        part = "lower" if "ids=lower" in source else "upper"
        return [{"name": "高清", "episodes": [{"title": f"第 {n} 集", "url": f"https://cdn.test/{part}-{n}.mp4"}
            for n in range(1, counts[part] + 1)]}]
    monkeypatch.setattr("app.vod.MacCMSProvider.chapters", chapters)
    return data, counts


def collect_parts(client, data):
    upper = client.post("/api/v1/resources/collect", json=data)
    assert upper.status_code == 200, upper.text
    lower = client.post("/api/v1/resources/collect", json={**data, "source": "https://source.test/api?ids=lower",
        "external_id": "200", "episode_offset": 12})
    assert lower.status_code == 200, lower.text
    return lower.json()["website_sources"]


def follow_payload(binding):
    return {"kind": "kazumi", **{k: binding[k] for k in ("work_id", "library_id", "season")},
        "binding": {k: v for k, v in binding.items() if k not in {"work_id", "library_id", "season"}}}


def test_part_sources_preserve_offsets_and_download_to_local_number(client, multipart):
    data, _ = multipart
    upper, lower = collect_parts(client, data)
    assert upper["episode_offset"] == 0 and lower["episode_offset"] == 12
    for binding, number in ((upper, 1), (lower, 13)):
        linked = client.get("/api/v1/resources/binding", params={"rule_id": data["rule_id"], "source": binding["source"] + "&ac=detail"}).json()
        assert linked["work_id"] == data["work_id"] and linked["binding"] == binding
        result = client.post("/api/v1/completion/preview", json=binding)
        assert result.status_code == 200, result.text
        preview = result.json()
        assert preview["entries"][0]["episode"] == number
        submitted = client.post("/api/v1/completion/submit", json={"preview_id": preview["preview_id"], "selected_ids": ["0"]})
        assert submitted.status_code == 200 and submitted.json()["added"] == 1
    with session() as db:
        assert {task.episode for task in db.scalars(select(DownloadTask))} == {1, 13}
        assert len(website_sources(db, data["work_id"])) == 2
    # Website numbering can already be absolute even when Bangumi starts from 1.
    override = {**data, "source": lower["source"], "external_id": "200", "source_episode_offset": 0}
    assert client.post("/api/v1/resources/collect", json=override).status_code == 200
    with session() as db:
        saved = next(item for item in website_sources(db, data["work_id"]) if item["source"] == lower["source"])
        assert saved["episode_offset"] == 0
        save_website_source(db, WebsiteInput(**{**saved, "mappings": {"1": 14}}))
    del override["source_episode_offset"]
    result = client.post("/api/v1/resources/collect", json=override).json()
    saved = next(item for item in result["website_sources"] if item["source"] == lower["source"])
    assert saved["episode_offset"] == 0 and saved["mappings"] == {"1": 14}
    work = client.get(f"/api/v1/works/{data['work_id']}").json()
    assert work["season_sources"]["1"]["parts"][1]["episode_offset"] == 12


async def test_same_season_parts_follow_independently_and_deduplicate_same_source(client, multipart):
    data, counts = multipart
    upper, lower = collect_parts(client, data)
    first_response = client.post("/api/v1/subscriptions", json=follow_payload(upper))
    second_response = client.post("/api/v1/subscriptions", json=follow_payload(lower))
    assert first_response.status_code == 200, first_response.text
    assert second_response.status_code == 200, second_response.text
    first, second = first_response.json(), second_response.json()
    assert first["id"] != second["id"] and (first["baseline"], second["baseline"]) == (1, 13)
    counts.update(upper=2, lower=2)
    repeated = client.post("/api/v1/subscriptions", json=follow_payload({**lower, "source": lower["source"] + "&ac=detail"})).json()
    assert repeated["id"] == second["id"] and repeated["baseline"] == 13
    assert client.put(f"/api/v1/subscriptions/{first['id']}", json=follow_payload(lower)).status_code == 400
    assert (await check_website(first["id"]))["added"] == 1
    assert (await check_website(second["id"]))["added"] == 1
    with session() as db:
        assert {task.episode for task in db.scalars(select(DownloadTask))} == {2, 14}
        assert len(website_sources(db, data["work_id"])) == 2
        assert len(list(db.scalars(select(Subscription)))) == 2
    assert client.post(f"/api/v1/subscriptions/{first['id']}/cancel").status_code == 200
    with session() as db:
        assert not db.get(Subscription, first["id"]).enabled
        assert db.get(Subscription, second["id"]).enabled


async def test_scan_secondary_part_nfo_reuses_work(client, media_fixture, monkeypatch):
    from app.media import scan_library
    with session() as db:
        work = save_metadata(db, subject(100), library_id=media_fixture["library_id"], target_season=1)
        identity = work.id
        save_metadata(db, subject(200), identity, target_season=1, binding_mode="add", episode_offset=12)
        count = len(list(db.scalars(select(Work))))
    folder = media_fixture["destination"] / "不同名称" / "Season 01"
    folder.mkdir(parents=True)
    video = folder / "Show S01E13.mkv"
    video.write_bytes(b"fixture-video")
    (folder / "season.nfo").write_text('<season><uniqueid type="bangumi">200</uniqueid></season>', encoding="utf-8")
    monkeypatch.setattr("app.media.probe", AsyncMock(return_value={}))
    await scan_library(media_fixture["library_id"], lambda *_: None)
    with session() as db:
        media = db.scalar(select(MediaFile).where(MediaFile.path == str(video)))
        assert (media.work_id, media.season, media.episode) == (identity, 1, 13)
        assert len(list(db.scalars(select(Work)))) == count


def test_retired_episodes_keep_history_but_do_not_inflate_missing_counts(client):
    with session() as db:
        identity = save_metadata(db, subject(100, 24), target_season=1).id
        previous = db.scalar(select(Episode).where(Episode.work_id == identity, Episode.number == 13)).id
        history = WatchProgress(key="history", context="context", media_key="episode13", position=80, duration=100,
            selection={"work_id": identity, "season": 1, "episodeKey": "opaque-13"}, client_session="test", sequence=1)
        db.add(history)
        db.flush()
        history_id = history.id
        save_metadata(db, subject(200, 12), identity, target_season=1)
        assert db.get(WatchProgress, history_id).position == 80
        assert db.get(Episode, previous).source_info["metadata_retired"]
        assert len(list(db.scalars(select(Episode).where(Episode.work_id == identity)))) == 24
    work = client.get(f"/api/v1/works/{identity}").json()
    assert (work["total"], work["missing"], len(work["episodes"])) == (12, 12, 12)
    with session() as db:
        save_metadata(db, subject(200, 13), identity, target_season=1, refresh=True)
        assert db.scalar(select(Episode.id).where(Episode.work_id == identity, Episode.number == 13)) == previous
        assert not db.get(Episode, previous).source_info.get("metadata_retired")
    work = client.get(f"/api/v1/works/{identity}").json()
    assert work["total"] == 13 and work["missing"] == 13


def test_later_subject_can_suggest_work_already_bound_to_provider(client, media_fixture, monkeypatch):
    identity = media_fixture["work_id"]
    with session() as db:
        save_metadata(db, {**subject(100), "title": "测试番剧"}, identity, target_season=1)
        later = {**subject(200), "title": "测试番剧 第二季"}
        matches = grouping_matches(db, later)
        assert len(matches) == 1 and matches[0]["work_id"] == identity and matches[0]["candidate"] and not matches[0]["exact"]
        assert grouping_matches(db, subject(100))[0]["exact"]
        assert not grouping_matches(db, {**later, "year": 1990})
    remote = AsyncMock()
    remote.detail.return_value = later
    monkeypatch.setitem(PROVIDERS, "bangumi", lambda: remote)
    assert client.post("/api/v1/metadata/import", json={"provider": "bangumi", "external_id": "200", "season": 2}).status_code == 400


def test_shared_page_returns_choices_and_respects_selected_season(client, multipart):
    data, _ = multipart
    upper, _ = collect_parts(client, data)
    with session() as db:
        save_website_source(db, WebsiteInput(**{**upper, "season": 2, "episode_offset": 12}))
    params = {"rule_id": upper["rule_id"], "source": upper["source"]}
    ambiguous = client.get("/api/v1/resources/binding", params=params).json()
    assert ambiguous["work_id"] == data["work_id"] and ambiguous["target_season"] is None and ambiguous["binding"] is None
    assert ambiguous["ambiguous"] and {item["target_season"] for item in ambiguous["bindings"]} == {1, 2}
    for number, offset in ((1, 0), (2, 12)):
        selected = client.get("/api/v1/resources/binding", params={**params, "work_id": data["work_id"], "season": number}).json()
        assert selected["target_season"] == number and selected["binding"]["episode_offset"] == offset
        assert not selected["ambiguous"]
    assert client.get("/api/v1/resources/binding", params={**params, "season": 3}).json() is None


def test_library_and_label_updates_do_not_reset_follow_baseline(client, multipart, environment):
    data, counts = multipart
    upper, _ = collect_parts(client, data)
    subscription = client.post("/api/v1/subscriptions", json=follow_payload(upper)).json()
    path = environment / "media" / "second-library"
    path.mkdir()
    library = client.post("/api/v1/libraries", json={"name": "新媒体库", "kind": "tv", "path": str(path)}).json()
    counts["upper"] = 2
    changed = client.put(f"/api/v1/subscriptions/{subscription['id']}", json={**subscription, "library_id": library["id"],
        "binding": {**subscription["binding"], "label": "上半部"}})
    assert changed.status_code == 200, changed.text
    assert changed.json()["baseline"] == subscription["baseline"] == 1
    binding = client.get("/api/v1/resources/binding", params={"rule_id": upper["rule_id"], "source": upper["source"]}).json()
    assert binding["library_id"] == library["id"] and binding["binding"]["label"] == "上半部"


def test_all_source_writes_reject_other_owner_and_removal_allows_rebinding(client, multipart):
    data, _ = multipart
    upper, lower = collect_parts(client, data)
    subscription = client.post("/api/v1/subscriptions", json=follow_payload(upper)).json()
    with session() as db:
        other = Work(title="另一作品", kind="tv", confirmed=True, library_id=data["library_id"])
        db.add(other)
        db.flush()
        other_id = other.id
    conflicting = {**upper, "work_id": other_id}
    for response in (
        client.post("/api/v1/subscriptions", json=follow_payload(conflicting)),
        client.post("/api/v1/completion/preview", json=conflicting),
        client.put(f"/api/v1/works/{other_id}/website-sources", json=conflicting),
        client.post("/api/v1/resources/collect", json={**data, "work_id": other_id, "external_id": ""}),
    ):
        assert response.status_code == 400 and "已关联" in response.json()["detail"]
    remove = {key: upper[key] for key in ("rule_id", "source", "season")}
    result = client.request("DELETE", f"/api/v1/works/{data['work_id']}/website-sources", json=remove)
    assert result.status_code == 200
    with session() as db:
        assert not db.get(Subscription, subscription["id"]).enabled
        assert db.get(Subscription, subscription["id"]).baseline == 1
        assert [item["source"] for item in website_sources(db, data["work_id"])] == [lower["source"]]
        assert len(list(db.scalars(select(Episode).where(Episode.work_id == data["work_id"])))) == 24
    rebound = client.post("/api/v1/subscriptions", json=follow_payload(conflicting))
    assert rebound.status_code == 200, rebound.text
    # Restoring the old subscription must not reclaim a source now owned by another work.
    assert client.post("/api/v1/subscriptions", json=follow_payload(upper)).status_code == 400
    linked = client.get("/api/v1/resources/binding", params={"rule_id": upper["rule_id"], "source": upper["source"]}).json()
    assert linked["work_id"] == other_id


def test_legacy_conflicting_sources_are_explicit_until_one_is_removed(client, multipart):
    data, _ = multipart
    upper, _ = collect_parts(client, data)
    with session() as db:
        other = Work(title="旧版重复作品", kind="tv", confirmed=True, library_id=data["library_id"])
        db.add(other)
        db.flush()
        other_id = other.id
        set_setting(db, "website_bindings:" + other_id, {"1": {**upper, "work_id": other_id}})
    result = client.get("/api/v1/resources/binding", params={"rule_id": upper["rule_id"], "source": upper["source"]}).json()
    assert result["ambiguous"] and result["work_id"] is None and len(result["bindings"]) == 2
    result = client.request("DELETE", f"/api/v1/works/{other_id}/website-sources", json={key: upper[key] for key in ("rule_id", "source", "season")})
    assert result.status_code == 200
    linked = client.get("/api/v1/resources/binding", params={"rule_id": upper["rule_id"], "source": upper["source"]}).json()
    assert not linked["ambiguous"] and linked["work_id"] == data["work_id"]


def test_source_notes_can_be_saved_without_starting_downloads(client, multipart):
    data, _ = multipart
    upper, _ = collect_parts(client, data)
    response = client.put(f"/api/v1/works/{data['work_id']}/website-sources", json={**upper, "label": "上半部 · 简体"})
    assert response.status_code == 200
    with session() as db:
        assert website_sources(db, data["work_id"])[0]["label"] == "上半部 · 简体"
        assert not db.scalar(select(DownloadTask)) and not db.scalar(select(Subscription))


@pytest.mark.parametrize("label", ["下半部 · 简体", "", "x" * 101, None])
def test_completion_accepts_updated_note_without_rebuilding_episode_preview(client, multipart, label):
    data, _ = multipart
    _, lower = collect_parts(client, data)
    preview = client.post("/api/v1/completion/preview", json={**lower, "label": "原备注"}).json()
    response = client.post("/api/v1/completion/submit", json={"preview_id": preview["preview_id"], "selected_ids": ["0"],
        "label": label, "episode_offset": 99, "season": 9})
    if label is None or len(label) > 100:
        assert response.status_code == 400
        with session() as db:
            assert not db.scalar(select(DownloadTask))
        return
    assert response.status_code == 200, response.text
    with session() as db:
        saved = next(item for item in website_sources(db, data["work_id"]) if item["source"] == lower["source"])
        assert saved["label"] == label and saved["episode_offset"] == 12
        task = db.scalar(select(DownloadTask).where(DownloadTask.work_id == data["work_id"]))
        assert (task.season, task.episode) == (1, 13)


def test_source_label_edit_works_offline_and_preserves_default_and_following(client, multipart, monkeypatch):
    data, _ = multipart
    upper, lower = collect_parts(client, data)
    subscription = client.post("/api/v1/subscriptions", json=follow_payload(upper)).json()
    # Keep the lower part as the default; renaming must not change that selection.
    with session() as db:
        save_website_source(db, WebsiteInput(**lower))
        db.get(Rule, data["rule_id"]).enabled = False
    chapters = AsyncMock(side_effect=AssertionError("Renaming must not contact the source"))
    monkeypatch.setattr("app.vod.MacCMSProvider.chapters", chapters)
    payload = {key: upper[key] for key in ("rule_id", "source", "season")}
    response = client.patch(f"/api/v1/works/{data['work_id']}/website-sources", json={**payload, "label": "  上半部 · 简体  "})
    assert response.status_code == 200, response.text
    with session() as db:
        from app.db import get_setting
        assert get_setting(db, "website_bindings:" + data["work_id"])["1"]["source"] == lower["source"]
        assert website_sources(db, data["work_id"])[0]["label"] == "上半部 · 简体"
        followed = db.get(Subscription, subscription["id"])
        assert followed.binding["label"] == "上半部 · 简体"
        assert followed.baseline == subscription["baseline"] and followed.next_check == subscription["next_check"]
        assert followed.enabled and not db.scalar(select(DownloadTask))
    assert client.patch(f"/api/v1/works/{data['work_id']}/website-sources", json={**payload, "season": 9, "label": "不存在"}).status_code == 400
    chapters.assert_not_called()


def test_playback_uses_confirmed_offsets_and_manual_mappings_without_guessing(client, multipart):
    data, counts = multipart
    upper, lower = collect_parts(client, data)
    counts.update(upper=2, lower=2)
    with session() as db:
        save_website_source(db, WebsiteInput(**{**lower, "mappings": {"1": 24}}))
    endpoint = f"/api/v1/rules/{data['rule_id']}/chapters"
    params = {"source": lower["source"] + "&ac=detail", "work_id": data["work_id"], "season": 1}
    chapters = client.get(endpoint, params=params).json()
    assert [(entry["local_season"], entry["local_episode"]) for entry in chapters[0]["episodes"]] == [(1, 24), (1, 14)]
    for unconfirmed in ({"source": lower["source"]}, {**params, "season": 2}, {**params, "work_id": "unknown"}):
        assert all("local_episode" not in entry for entry in client.get(endpoint, params=unconfirmed).json()[0]["episodes"])
    with session() as db:
        save_website_source(db, WebsiteInput(**{**upper, "season": 2}))
    ambiguous = client.get(endpoint, params={"source": upper["source"], "work_id": data["work_id"]}).json()
    assert all("local_episode" not in entry for entry in ambiguous[0]["episodes"])


def test_episode_action_links_only_to_active_task_in_same_season(client, media_fixture):
    work_id = media_fixture["work_id"]
    with session() as db:
        tasks = [DownloadTask(work_id=work_id, season=season, episode=2, state=state,
            title="第二集", uri="https://example.test/episode", resource_key=f"task-{season}-{state}")
            for season, state in ((1, "paused"), (1, "cancelled"), (2, "downloading"))]
        db.add_all(tasks)
        db.flush()
        task_id = tasks[0].id
    work = client.get(f"/api/v1/works/{work_id}").json()
    episodes = {entry["number"]: entry for entry in work["episodes"]}
    assert episodes[1]["state"] == "collected" and episodes[1]["download_id"] is None
    assert episodes[2]["state"] == "downloading" and episodes[2]["download_id"] == task_id
    with session() as db:
        db.get(DownloadTask, task_id).state = "archived"
    episode = client.get(f"/api/v1/works/{work_id}").json()["episodes"][1]
    assert episode["state"] == "missing" and episode["download_id"] is None
