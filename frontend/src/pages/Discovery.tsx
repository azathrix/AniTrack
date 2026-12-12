import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useInfiniteQuery, useQueries, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, CalendarDays, Clapperboard, Plus, Search, Sparkles } from "lucide-react";
import { api, post, type Row } from "../api";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { Badge, Empty, ErrorState, Field, Loading, PageHead, Poster, useAction } from "../components/shared";
import { MatchDialog } from "../components/dialogs";
import { CinemaPanel } from "./Cinema";
import { DiscoveryCard } from "../components/discovery-card";
import { saveDiscoveryState, useDiscoveryScroll } from "../lib/discovery-state";
import { usePlaybackNavigation } from "../lib/playback";

export function DiscoveryPage({ onOpen }: { onOpen: (id: string, season?: number) => void }) {
  const play = usePlaybackNavigation();
  const client = useQueryClient();
  const location = useLocation(), navigate = useNavigate(), searchPage = location.pathname === "/discover/search";
  const loadMore = useRef<HTMLDivElement>(null);
  const [params, setParams] = useSearchParams();
  const mode = params.get("tab") === "cinema" ? "cinema" : params.get("tab") === "calendar" ? "calendar" : "trending";
  function setMode(nextMode: string) {
    const next = new URLSearchParams(params);
    if (nextMode === "trending") next.delete("tab");
    else next.set("tab", nextMode);
    setParams(next);
  }
  const search = searchPage ? params.get("q") || "" : "";
  const day = params.has("day") ? Number(params.get("day")) : new Date().getDay() || 7, tag = params.get("tag") || "";
  function setFilter(key: string, value: string) { const next = new URLSearchParams(params); next.set(key, value); setParams(next, { replace: true }); }
  const [q, setQ] = useState(search),
    [selected, setSelected] = useState<Row | null>(null),
    [importCandidate, setImportCandidate] = useState<Row | null>(null),
    { run, busy } = useAction();
  useEffect(() => setQ(search), [search, mode]);
  const query = useInfiniteQuery({
    queryKey: ["discover", mode, search, day, tag],
    enabled: mode !== "cinema",
    initialPageParam: 0,
    getNextPageParam: (last: Row[], pages: Row[][]) => {
      if ((mode === "calendar" && !search) || !last.length) return undefined;
      const previous = new Set(pages.slice(0, -1).flat().map(item => item.external_id));
      return last.some(item => !previous.has(item.external_id)) ? pages.reduce((sum, items) => sum + items.length, 0) : undefined;
    },
    queryFn: ({ pageParam, signal }) =>
      api<Row[]>(
        `/discover?mode=${mode}&q=${encodeURIComponent(search)}&day=${day}&tag=${encodeURIComponent(mode === "trending" ? tag : "")}&offset=${pageParam}`, { signal },
      ),
    staleTime: 300000,
    gcTime: 30 * 60 * 1000,
    refetchOnMount: false,
  });
  useDiscoveryScroll(location.pathname + location.search, mode !== "cinema" && !!query.data);
  const pendingIds = [...new Set((query.data?.pages.flat() || []).filter(item => item.grouping_pending).map(item => item.external_id))];
  const associationBatches = Array.from({ length: Math.ceil(pendingIds.length / 24) }, (_, i) => pendingIds.slice(i * 24, i * 24 + 24));
  const associations = useQueries({ queries: associationBatches.map(ids => {
    return { queryKey: ["discover", "associations", ids], enabled: mode !== "cinema" && ids.length > 0,
      queryFn: ({ signal }: { signal: AbortSignal }) => api<Row[]>("/discover/associations", { method: "POST", body: JSON.stringify({ ids }), signal }),
      staleTime: 300000, retry: false };
  }) });
  const resolved = new Map(associations.flatMap(result => result.data || []).map(item => [item.external_id, item]));
  const discoveries = [...new Map((query.data?.pages.flat() || []).map(item => {
    const match = resolved.get(item.external_id);
    return [item.external_id, match ? { ...item, ...match, group_matches: match.group_matches?.length ? match.group_matches : item.group_matches } : item];
  })).values()];
  useEffect(() => {
    const target = loadMore.current;
    if (mode === "cinema" || !target || !query.hasNextPage || query.isFetching || query.isFetchNextPageError || selected) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) void query.fetchNextPage({ cancelRefetch: false });
    }, { rootMargin: "200px 0px" });
    observer.observe(target);
    return () => observer.disconnect();
  }, [mode, query.data, query.hasNextPage, query.isFetching, query.isFetchNextPageError, query.fetchNextPage, selected]);
  async function collect() {
    if (!selected) return;
    if (selected.kind !== "movie") {
      setImportCandidate(selected);
      setSelected(null);
      return;
    }
    const work = await run(
      () =>
        post("/metadata/import", {
          provider: selected.provider || "bangumi",
          external_id: selected.external_id,
          kind: selected.kind || "tv",
        }),
      "已加入媒体库",
    );
    if (work) {
      setSelected(null);
      onOpen(work.id);
    }
  }
  return (
    <>
      <PageHead
        title={searchPage ? "搜索" : "发现"}
        description=""
      />
      <div className="section-toolbar">
        {searchPage ? <Button variant="ghost" onClick={() => location.state?.returnTo ? navigate(-1) : navigate(mode === "cinema" ? "/discover?tab=cinema" : "/discover")}><ArrowLeft size={17} />返回</Button> : <div className="tabs">
          <button
            className={mode === "trending" ? "active" : ""}
            onClick={() => {
              setMode("trending");
            }}
          >
            <Sparkles size={16} />
            热门推荐
          </button>
          <button className={mode === "cinema" ? "active" : ""} onClick={() => setMode("cinema")}>
            <Clapperboard size={16} />
            影视
          </button>
          <button
            className={mode === "calendar" ? "active" : ""}
            onClick={() => {
              setMode("calendar");
            }}
          >
            <CalendarDays size={16} />
            放送时间表
          </button>
        </div>}
        <form
          className="inline-search"
          onSubmit={(e) => {
            e.preventDefault();
            if (!q.trim()) return;
            if (mode === "cinema") {
              saveDiscoveryState(`job:vod:${q.trim()}`, null);
              saveDiscoveryState(`pages:vod:${q.trim()}`, {});
              void client.resetQueries({ queryKey: ["source-search-job", "vod", q.trim()], exact: true });
            } else void client.resetQueries({ queryKey: ["discover", "trending", q.trim()] });
            navigate(`/discover/search?${new URLSearchParams({ tab: mode === "cinema" ? "cinema" : "trending", q: q.trim() })}`, { state: { returnTo: searchPage ? location.state?.returnTo : location.pathname + location.search } });
          }}
        >
          <Search size={17} />
          <input
            aria-label="搜索来源"
            placeholder={mode === "cinema" ? "电影、剧集名称" : "发现一部番剧…"}
            required
            maxLength={200}
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
          <Button size="sm" variant="ghost">
            搜索
          </Button>
        </form>
      </div>
      {mode === "cinema" ? <CinemaPanel onOpen={onOpen} onCollect={setSelected} search={searchPage ? search : undefined} /> : <>
      {mode === "trending" && !searchPage && <div className="discovery-categories"><div className="weekday-tabs">{["", "恋爱", "奇幻", "战斗", "日常", "搞笑", "科幻", "悬疑", "冒险", "运动", "音乐", "治愈"].map(value => <button key={value} className={tag === value ? "active" : ""} onClick={() => setFilter("tag", value)}>{value || "全部"}</button>)}</div></div>}
      {mode === "calendar" && !searchPage && (
        <div className="weekday-tabs">
          {["整周", "周一", "周二", "周三", "周四", "周五", "周六", "周日"].map(
            (name, i) => (
              <button
                className={day === i ? "active" : ""}
                key={i}
                onClick={() => setFilter("day", String(i))}
              >
                {name}
              </button>
            ),
          )}
        </div>
      )}
      {query.isLoading ? (
        <Loading />
      ) : query.error && !discoveries.length ? (
        <ErrorState error={query.error} retry={() => query.refetch()} />
      ) : !discoveries.length ? (
        <Empty
          title="暂时没有找到作品"
          description="试试其他名称，或切换推荐与时间表。"
          icon="search"
        />
      ) : (
        <div className="poster-grid discovery-grid">
          {discoveries.map((item: Row) => (
            <DiscoveryCard key={item.external_id} item={item} onPlay={() => play(item)} onOpen={() => item.work_id ? onOpen(item.work_id, item.group_matches?.find((match: Row) => match.exact && match.work_id === item.work_id)?.season ?? undefined) : item.group_matches?.length ? setImportCandidate(item) : setSelected(item)} />
          ))}
        </div>
      )}
      {query.hasNextPage && <div ref={loadMore} className="discovery-load-more">
        {query.isFetchingNextPage ? <span role="status">加载中…</span> : query.isFetchNextPageError && <><span>加载失败</span><Button variant="outline" onClick={() => query.fetchNextPage({ cancelRefetch: false })}>重试</Button></>}
      </div>}
      </>}
      <Dialog
        title="发现作品"
        open={!!selected}
        onClose={() => setSelected(null)}
      >
        {selected && (
          <>
            <div className="discovery-detail">
              <Poster title={selected.title} url={selected.poster} />
              <div>
                <h2>{selected.title}</h2>
                <p>{selected.original_title}</p>
                <Badge>{selected.year}</Badge>
              </div>
            </div>
            <p className="overview">
              {selected.overview ||
                "暂无简介"}
            </p>
            <Field label="入库类型">
              <select
                value={selected.kind}
                onChange={(e) =>
                  setSelected({ ...selected, kind: e.target.value })
                }
              >
                <option value="tv">剧集</option>
                <option value="movie">电影</option>
              </select>
            </Field>
            <div className="dialog-footer">
              <Button disabled={busy} onClick={collect}>
                <Plus size={16} />
                {busy ? "正在录入…" : "加入作品库"}
              </Button>
            </div>
          </>
        )}
      </Dialog>
      {importCandidate && <MatchDialog files={[]} initialCandidate={importCandidate} onClose={() => setImportCandidate(null)} onMatched={work => { query.refetch(); onOpen(work.id); }} />}
    </>
  );
}
