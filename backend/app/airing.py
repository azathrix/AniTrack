"""Season completion needs positive provider evidence, never absence from a calendar."""
from datetime import date

from .db import get_setting, set_setting


def aired(value):
    try:
        return date(1900, 1, 1) < date.fromisoformat(value) <= date.today()
    except (ValueError, TypeError):
        return False


def store_airing(db, work_id, data, season=1):
    states = {}
    if data.get("provider") == "bangumi":
        episodes = [e for e in data.get("source_episodes", []) if e.get("type") == 0]
        total = data.get("episode_count") or 0
        # A filled episode list alone is not a declared final count.
        ended = bool(total and len(episodes) == total and {e.get("number") for e in episodes} == set(range(1, total + 1))
            and all(aired(e.get("air_date")) for e in episodes))
        states[str(season)] = {"ended": ended, "final_episode": max((int(e["number"]) for e in episodes if e.get("number") and float(e["number"]).is_integer()), default=0)}
    elif data.get("provider") == "tmdb":
        seasons = [s["number"] for s in data.get("seasons", []) if s["number"] > 0]
        for number in seasons:
            episodes = [e for e in data.get("episodes", []) if e["season"] == number]
            all_aired = bool(episodes and all(aired(e.get("air_date")) for e in episodes))
            ended = all_aired and (data.get("airing_status") == "Ended" or number < max(seasons))
            states[str(number)] = {"ended": ended, "final_episode": max((e["number"] for e in episodes), default=0)}
    set_setting(db, "airing:" + work_id, {**get_setting(db, "airing:" + work_id), **states, "_checked": True})


def season_airing(db, work_id, season):
    return get_setting(db, "airing:" + work_id).get(str(season), {})
