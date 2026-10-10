from app.db import session
from app.models import Library, MediaFile, Work


def test_works_filter_by_library_includes_shared_files_without_duplicates(client, environment):
    with session() as db:
        anime = Library(name="动画", path=str(environment / "media" / "anime"))
        series = Library(name="电视剧", path=str(environment / "media" / "series"))
        empty = Library(name="待收录", path=str(environment / "media" / "empty"))
        db.add_all([anime, series, empty])
        db.flush()
        first = Work(title="动画作品", library_id=anime.id, confirmed=True)
        second = Work(title="电视剧作品", library_id=series.id)
        shared = Work(title="共同作品", library_id=anime.id, confirmed=True)
        unassigned = Work(title="未分库作品")
        db.add_all([first, second, shared, unassigned])
        db.flush()
        for number in [1, 2]:
            db.add(MediaFile(path=str(environment / "media" / "series" / f"shared-{number}.mkv"),
                library_id=series.id, work_id=shared.id, state="organized"))
        db.add(MediaFile(path=str(environment / "media" / "series" / "removed.mkv"),
            library_id=series.id, work_id=first.id, state="missing"))
        anime_id, series_id, empty_id = anime.id, series.id, empty.id

    def titles(**params):
        response = client.get("/api/v1/works", params=params)
        assert response.status_code == 200
        return sorted(work["title"] for work in response.json())

    assert titles(library_id=anime_id) == sorted(["动画作品", "共同作品"])
    assert titles(library_id=series_id) == sorted(["电视剧作品", "共同作品"])
    assert titles(library_id=empty_id) == []
    assert titles(library_id="does-not-exist") == []
    assert titles(library_id=series_id, status="unmatched") == ["电视剧作品"]
    assert titles(library_id=series_id, q="共同") == ["共同作品"]
    assert titles(library_id=series_id, kind="movie") == []
    assert len(titles()) == 4
