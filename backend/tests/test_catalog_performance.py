from sqlalchemy import event, update

from app import db
from app.main import works
from app.media import episode_status
from app.models import DownloadTask, Episode, Job, MediaFile, OrganizationPlan, Work
from app.review import count_pending, file_views


def test_catalog_query_count_does_not_grow_per_work(client, media_fixture):
    with db.session() as session:
        for i in range(100):
            work = Work(title=f"分页作品{i:03}", kind="tv", confirmed=True, library_id=media_fixture["library_id"])
            session.add(work)
            session.flush()
            session.add_all(Episode(work_id=work.id, season=1, number=j, air_date="2020-01-01")
                for j in range(1, 13))
    statements = []
    def record(_, __, statement, *args):
        statements.append(statement)
    event.listen(db.engine, "before_cursor_execute", record)
    try:
        result = works(page=0, page_size=24)
        assert len(result) == 101
        assert len(statements) <= 6
        statements.clear()
        page = works(q="分页作品", page=3, page_size=24)
        assert page["total"] == 100 and len(page["items"]) == 24 and page["page"] == 3
        assert len(statements) <= 8
        assert sum("LIMIT" in statement for statement in statements) >= 2
    finally:
        event.remove(db.engine, "before_cursor_execute", record)
    first = client.get("/api/v1/works?page=1&page_size=24&q=分页作品").json()
    last = client.get("/api/v1/works?page=999&page_size=24&q=分页作品").json()
    assert last["page"] == 5 and len(last["items"]) == 4
    assert not {w["id"] for w in first["items"]} & {w["id"] for w in last["items"]}
    assert client.get("/api/v1/works?page=1&page_size=101").status_code == 422


def test_catalog_stats_match_episode_status_and_filter_before_paging(client, media_fixture):
    work_id = media_fixture["work_id"]
    with db.session() as session:
        media = session.get(MediaFile, media_fixture["file_id"])
        media.episode_end = 2
        session.add(Episode(work_id=work_id, season=0, number=1, air_date="2020-01-01"))
        session.add(Episode(work_id=work_id, season=2, number=1, air_date="2020-01-01"))
        session.add(DownloadTask(work_id=work_id, title="paused", season=0, episode=1, uri="https://fixture/a",
            resource_key="paused", state="paused"))
        session.add(MediaFile(work_id=work_id, library_id=media_fixture["library_id"],
            path="/fixture/missing.mkv", season=2, episode=1, state="missing"))
        session.add(Work(title="无集数电影", kind="movie", confirmed=False))
    with db.session() as session:
        statuses = episode_status(session, work_id)
    page = client.get("/api/v1/works?page=1&page_size=1&status=missing").json()
    assert page["total"] == 1
    item = page["items"][0]
    assert item["id"] == work_id and item["total"] == len(statuses)
    for key, state in [("collected", "collected"), ("missing", "missing")]:
        assert item[key] == sum(row["state"] == state for row in statuses)
    assert item["file_count"] == 1
    assert client.get("/api/v1/works?page=1&status=unmatched").json()["total"] == 1


def test_pending_cache_matches_queue_and_invalidates_only_committed_changes(client, media_fixture, monkeypatch):
    import app.review as review
    original = review.file_views
    calls = []
    def tracked(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(review, "file_views", tracked)
    def check():
        with db.session() as session:
            expected = sum(bool(row["needs_attention"]) for row in original(session))
        assert client.get("/api/v1/summary").json()["pending"] == expected
        return expected
    assert check() == 0
    assert check() == 0
    assert len(calls) == 1
    with db.session() as session:
        session.get(MediaFile, media_fixture["file_id"]).media_info = {"duration": 300}
        session.add(Job(kind="sync_downloads", state="completed"))
    assert check() == 0 and len(calls) == 1
    with db.session() as session:
        session.get(MediaFile, media_fixture["file_id"]).state = "missing"
    assert check() == 1 and len(calls) == 2
    with db.SessionLocal() as session:
        session.get(MediaFile, media_fixture["file_id"]).state = "matched"
        session.flush()
        assert count_pending(session) == 0  # Never cache an uncommitted view.
        session.rollback()
    previous_calls = len(calls)
    assert check() == 1 and len(calls) == previous_calls
    with db.session() as session:
        session.execute(update(MediaFile).where(MediaFile.id == media_fixture["file_id"]).values(state="matched"))
    assert check() == 0 and len(calls) == previous_calls + 1


def test_pending_cache_tracks_plans_jobs_download_handoff_and_progress(client, media_fixture):
    def check():
        with db.session() as session:
            assert count_pending(session) == sum(bool(row["needs_attention"]) for row in file_views(session))
            return count_pending(session)
    assert check() == 0
    with db.session() as session:
        plan = OrganizationPlan(state="preview", entries=[{"file_id": media_fixture["file_id"], "status": "ready"}])
        session.add(plan)
        session.flush()
        plan_id = plan.id
    assert check() == 1
    with db.session() as session:
        job = Job(kind="archive", state="queued", payload={"plan_id": plan_id})
        session.add(job)
        session.flush()
        job_id = job.id
    assert check() == 0
    with db.session() as session:
        session.get(Job, job_id).state = "failed"
    assert check() == 1
    with db.session() as session:
        plan = session.get(OrganizationPlan, plan_id)
        plan.state, plan.entries = "completed", [{"file_id": media_fixture["file_id"], "status": "completed"}]
        session.get(Job, job_id).state = "completed"
        task = DownloadTask(title="handoff", uri="https://fixture/movie", resource_key="handoff",
            state="completed", details={"file_ids": [media_fixture["file_id"]]})
        session.add(task)
        session.flush()
        task_id = task.id
    assert check() == 1
    with db.session() as session:
        session.get(DownloadTask, task_id).state = "ready_to_archive"
    assert check() == 0
    with db.session() as session:
        session.get(Work, media_fixture["work_id"]).confirmed = False
    assert check() == 1


def test_commit_during_count_cannot_publish_stale_cache(client, media_fixture, monkeypatch):
    import app.review as review
    original = review.file_views
    changed = False
    def count_with_commit(*args, **kwargs):
        nonlocal changed
        value = original(*args, **kwargs)
        if not changed:
            changed = True
            with db.session() as writer:
                writer.get(MediaFile, media_fixture["file_id"]).state = "missing"
        return value
    monkeypatch.setattr(review, "file_views", count_with_commit)
    with db.session() as reader:
        assert count_pending(reader) == 0
    with db.session() as reader:
        assert count_pending(reader) == 1
