import { useEffect, useRef, useState } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { Navigate, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { SourceSearch } from "../components/source-search";
import { api, type Row } from "../api";
import { SourceImport } from "../components/source-import";
import { DiscoveryCard } from "../components/discovery-card";
import { Empty, ErrorState, Loading } from "../components/shared";
import { Button } from "../components/ui/button";
import { useDiscoveryScroll } from "../lib/discovery-state";
import { usePlaybackNavigation } from "../lib/playback";

export function CinemaPanel({ onOpen, onCollect, search }: { onOpen: (id: string) => void; onCollect: (item: Row) => void; search?: string }) {
  const navigate = useNavigate(), location = useLocation();
  const playMetadata = usePlaybackNavigation();
  const [selected, setSelected] = useState<Row | null>(null);
  function play(source: Row) {
    if (!source.rule_id) { playMetadata(source); return; }
    // Source and item IDs keep unrelated same-name films out of one history entry.
    const context = `anitrick:watch:vod:${source.rule_id}:${new URL(source.source).searchParams.get("ids")}`;
    const params = new URLSearchParams({ context, rule: source.rule_id, source: source.source,
      title: source.title, source_name: source.rule_name, poster: source.poster || "", kind: source.kind || "", work: source.work_id || "" });
    navigate(`/watch?${params}`, { state: { returnTo: location.pathname + location.search } });
  }
  const open = (source: Row) => source.work_id ? onOpen(source.work_id) : source.rule_id ? setSelected(source) : onCollect(source);
  const card = (source: Row) => <DiscoveryCard key={cinemaKey(source)} item={source} onPlay={() => play(source)} onOpen={() => open(source)} />;
  return <>{search !== undefined ? <SourceSearch key={search} title={search} scope="vod" hideSearch onSelect={open} renderCard={card} /> : <CinemaRecommendations renderCard={card} paused={!!selected} />}
    {selected && <SourceImport source={selected} onClose={() => setSelected(null)} onCollected={work => onOpen(work.id)} />}</>;
}

const cinemaKey = (item: Row) => item.rule_id ? `${item.rule_id}:${item.source}` : `${item.provider}:${item.kind}:${item.external_id}`;

function CinemaRecommendations({ renderCard, paused }: { renderCard: (source: Row) => React.ReactNode; paused: boolean }) {
  const [params, setParams] = useSearchParams(), more = useRef<HTMLDivElement>(null);
  const kind = params.get("kind") || "";
  const refresh = useRef(0);
  const query = useInfiniteQuery({ queryKey: ["cinema-recommendations", kind], initialPageParam: { page: 1, catalog: "" },
    queryFn: ({ pageParam, signal }) => api<Row>(`/discover/cinema?page=${pageParam.page}&catalog=${pageParam.catalog}&kind=${kind}&progressive=true&refresh=${refresh.current}`, { signal }),
    refetchInterval: query => !query.state.error && query.state.data?.pages.some(page => page.loading) ? 1000 : false,
    getNextPageParam: (last, pages) => {
      if (last.loading || !last.has_more || pages.length >= 100) return undefined;
      const seen = new Set(pages.slice(0, -1).flatMap(p => p.items.map(cinemaKey)));
      return !last.items.length || last.items.some((i: Row) => !seen.has(cinemaKey(i))) ? { page: pages.length + 1, catalog: last.catalog as string } : undefined;
    }, staleTime: 300000, gcTime: 30 * 60 * 1000, refetchOnMount: false });
  const items = [...new Map<string, Row>((query.data?.pages.flatMap(p => p.items) || []).map(i => [cinemaKey(i), i])).values()];
  const errors = query.data?.pages.flatMap(p => p.errors || []) || [];
  const loading = query.isLoading || !!query.data?.pages.some(page => page.loading);
  const retry = () => { refresh.current = Date.now(); void query.refetch(); };
  useDiscoveryScroll(`cinema:${kind}`, !!query.data);
  useEffect(() => {
    if (!more.current || paused || !query.hasNextPage || query.isFetching || query.isFetchNextPageError) return;
    const observer = new IntersectionObserver(([entry]) => { if (entry.isIntersecting) void query.fetchNextPage({ cancelRefetch: false }); }, { rootMargin: "200px 0px" });
    observer.observe(more.current);
    return () => observer.disconnect();
  }, [paused, query.data, query.isFetching, query.hasNextPage, query.isFetchNextPageError, kind]);
  return <>
    <div className="weekday-tabs">{[["", "全部"], ["movie", "电影"], ["tv", "剧集"]].map(([value, label]) => <button key={value} className={kind === value ? "active" : ""} onClick={() => { const next = new URLSearchParams(params); if (value) next.set("kind", value); else next.delete("kind"); setParams(next, { replace: true }); }}>{label}</button>)}</div>
    {query.error && !items.length ? <ErrorState error={query.error} retry={retry} /> : loading && !items.length ? <Loading /> : <div className="poster-grid discovery-grid">{items.filter(i => !kind || i.kind === kind).map(renderCard)}</div>}
    {errors.length > 0 && <div className="source-error"><span>{[...new Set(errors.map(e => e.name))].join("、")}暂时无法加载</span><Button size="sm" variant="outline" disabled={query.isFetching} onClick={retry}>重试</Button></div>}
    {!loading && !query.error && !items.length && !query.hasNextPage && !errors.length && <Empty title="暂无影视" description="请在设置中启用影视规则。" />}
    {loading && items.length > 0 && <div className="discovery-load-more" role="status">加载中…</div>}
    {query.hasNextPage && <div className="discovery-load-more" ref={more}>{query.isFetchingNextPage ? <span role="status">加载中…</span> : query.isFetchNextPageError && <Button variant="outline" onClick={() => query.fetchNextPage()}>重试</Button>}</div>}
  </>;
}

export function CinemaRedirect() {
  const [params] = useSearchParams();
  const next = new URLSearchParams(params);
  next.set("tab", "cinema");
  return <Navigate to={`${next.get("q") ? "/discover/search" : "/discover"}?${next}`} replace />;
}
