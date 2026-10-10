import { useLocation, useNavigate } from "react-router-dom";
import type { Row } from "../api";

export function usePlaybackNavigation() {
  const navigate = useNavigate(), location = useLocation();
  return (work: Row) => {
    const params = new URLSearchParams();
    if (work.work_id || work.id) params.set("work", work.work_id || work.id);
    else if (work.external_id) params.set("subject", work.external_id);
    if (work.title) params.set("title", work.title);
    navigate(`/watch?${params}`, { state: { returnTo: location.pathname + location.search } });
  };
}
