import pytest
from sqlalchemy import select

from app.db import session
from app.models import DownloadTask, Job, MediaFile, Work


@pytest.mark.parametrize("endpoint", ["downloads", "jobs"])
@pytest.mark.parametrize("blocker", ["active", "legacy", "collected", "none", "missing"])
def test_movie_retry_reserves_work_and_respects_existing_content(client, media_fixture, endpoint, blocker):
    with session() as db:
        work = Work(title="电影重试", kind="movie", confirmed=True)
        db.add(work)
        db.flush()
        task = DownloadTask(work_id=work.id, title=work.title, uri="https://fixture.test/old.mp4",
            resource_key="old-movie", state="failed", details={"builtin": True})
        db.add(task)
        db.flush()
        job = Job(kind="download", state="failed", payload={"task_id": task.id})
        db.add(job)
        if blocker in {"active", "legacy"}:
            db.add(DownloadTask(work_id=work.id, title=work.title, uri="https://fixture.test/new.mp4",
                resource_key="new-movie", state="downloading",
                episode_key=f"{work.id}:movie" if blocker == "active" else None))
        if blocker in {"collected", "missing"}:
            db.add(MediaFile(work_id=work.id, library_id=media_fixture["library_id"], path="/fixture/movie.mkv",
                state="organized" if blocker == "collected" else "missing"))
        db.flush()
    response = client.post(f"/api/v1/downloads/{task.id}/action", json={"action": "retry"}) if endpoint == "downloads" else (
        client.post(f"/api/v1/jobs/{job.id}/retry"))
    allowed = blocker in {"none", "missing"}
    assert response.status_code == (200 if allowed else 400), response.text
    with session() as db:
        stored = db.get(DownloadTask, task.id)
        assert stored.state == ("queued" if allowed else "failed")
        assert stored.episode_key == (f"{work.id}:movie" if allowed else None)
        assert len(list(db.scalars(select(Job).where(Job.state == "queued")))) == int(allowed)


def test_new_movie_download_rejects_already_collected_file(client, media_fixture):
    with session() as db:
        work = db.get(Work, media_fixture["work_id"])
        work.kind = "movie"
    response = client.post("/api/v1/downloads", json={"uri": "https://fixture.test/new.mp4",
        "work_id": work.id, "builtin": True})
    assert response.status_code == 400 and "已经入库" in response.json()["detail"]
