import { useLocation, useNavigate } from "react-router-dom";
import type { Row } from "../api";

export function usePlaybackNavigation() {
  const navigate = useNavigate(), location = useLocation();
  return (work: Row) => {
    const params = new URLSearchParams();
    if (work.work_id || work.id) params.set("work", work.work_id || work.id);
    else if (work.external_id) {
      if (work.provider === "tmdb") {
        params.set("tmdb", work.external_id);
        params.set("context", `anitrick:watch:tmdb:${work.kind}:${work.external_id}`);
      } else params.set("subject", work.external_id);
    }
    const season = work.target_season ?? work.group_matches?.find((match: Row) => match.exact && match.work_id === work.work_id)?.season;
    if (work.kind === "tv" && season != null) params.set("season", String(season));
    if (work.target_episode != null) params.set("episode", String(work.target_episode));
    if (work.title) params.set("title", work.title);
    if (work.kind) params.set("kind", work.kind);
    if (work.poster) params.set("poster", work.poster);
    navigate(`/watch?${params}`, { state: { returnTo: location.pathname + location.search } });
  };
}
