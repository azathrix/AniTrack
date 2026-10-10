from app.airing import season_airing, store_airing
from app.db import session


def test_declared_total_and_all_dates_required(client):
    data = {"provider": "bangumi", "episode_count": 2, "source_episodes": [
        {"number": 1, "type": 0, "air_date": "2020-01-01"},
        {"number": 2, "type": 0, "air_date": "2020-01-08"}]}
    with session() as db:
        store_airing(db, "work", data)
        assert season_airing(db, "work", 1)["ended"]
        store_airing(db, "work", {**data, "episode_count": 0})
        assert not season_airing(db, "work", 1)["ended"]
        store_airing(db, "work", {**data, "episode_count": 3})
        assert not season_airing(db, "work", 1)["ended"]
        data["source_episodes"][1]["air_date"] = "2099-01-01"
        store_airing(db, "work", data)
        assert not season_airing(db, "work", 1)["ended"]


def test_returning_series_does_not_finish_latest_season(client):
    data = {"provider": "tmdb", "airing_status": "Returning Series", "seasons": [{"number": 1}, {"number": 2}],
        "episodes": [{"season": n, "number": 1, "air_date": "2020-01-01"} for n in [1, 2]]}
    with session() as db:
        store_airing(db, "work", data)
        assert season_airing(db, "work", 1)["ended"]
        assert not season_airing(db, "work", 2)["ended"]
        store_airing(db, "work", {**data, "airing_status": "Ended"})
        assert season_airing(db, "work", 2)["ended"]
