import { useEffect, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, post, type Row } from "../api";
import { Button } from "./ui/button";
import { Empty, Loading, Poster } from "./shared";
import { Pagination } from "./pagination";
import { readDiscoveryState, saveDiscoveryState, useDiscoveryScroll } from "../lib/discovery-state";

export function SourceSearch({ title, onSelect, scope = "website", onSearch, renderCard, hideSearch = false }: { title: string; onSelect: (source: Row) => void; scope?: "website" | "vod"; onSearch?: (query: string) => void; renderCard?: (source: Row) => ReactNode; hideSearch?: boolean }) {
  const client = useQueryClient();
  const [q, setQ] = useState(title), [submitted, setSubmitted] = useState(title.trim()), [error, setError] = useState("");
  const stateKey = `${scope}:${submitted}`;
  const [kind, setKind] = useState(() => readDiscoveryState(`kind:${stateKey}`, ""));
  const [pages, setPages] = useState<Record<string, number>>(() => readDiscoveryState(`pages:${stateKey}`, {}));
  useEffect(() => { setSubmitted(title.trim()); setQ(title); }, [title]);
  useEffect(() => { setKind(readDiscoveryState(`kind:${stateKey}`, "")); setPages(readDiscoveryState(`pages:${stateKey}`, {})); }, [stateKey]);
  const job = useQuery({ queryKey: ["source-search-job", scope, submitted], enabled: !!submitted,
    staleTime: Infinity, gcTime: 30 * 60 * 1000, retry: false,
    queryFn: async () => {
      const cached = readDiscoveryState<{ id: string; expires: number } | null>(`job:${stateKey}`, null);
      if (cached && cached.expires > Date.now()) return cached;
      const result = await post<Row>("/resources/search", { q: submitted, scope });
      const value = { id: result.id as string, expires: Date.now() + 30 * 60 * 1000 };
      saveDiscoveryState(`job:${stateKey}`, value);
      return value;
    } });
  const id = job.data?.id || "", busy = job.isLoading;
  useEffect(() => setPages(readDiscoveryState(`pages:${stateKey}`, {})), [stateKey, id]);
  const query = useQuery({ queryKey: ["source-picker", id], queryFn: ({ signal }) => api<Row>(`/resources/search/${id}`, { signal }), enabled: !!id,
    refetchInterval: query => ["queued", "running"].includes(query.state.data?.state) ? 1000 : false });
  const groups: Row[] = query.data?.result?.groups?.filter((g: Row) => g.kind !== "rss") || [];
  useDiscoveryScroll(`search:${stateKey}`, hideSearch && !!query.data);
  return <section className="source-search">
    {!hideSearch && <form className="search-toolbar" onSubmit={e => { e.preventDefault(); if (!q.trim()) return;
      saveDiscoveryState(`job:${scope}:${q.trim()}`, null); saveDiscoveryState(`pages:${scope}:${q.trim()}`, {}); setPages({});
      void client.resetQueries({ queryKey: ["source-search-job", scope, q.trim()], exact: true });
      setSubmitted(q.trim()); onSearch?.(q.trim());
    }}><input aria-label="搜索来源" placeholder={scope === "vod" ? "电影、剧集名称" : "作品名"} required maxLength={200} value={q} onChange={e => setQ(e.target.value)} /><Button disabled={busy}>搜索</Button></form>}
    {scope === "vod" && <div className="tabs compact">{[["", "全部"], ["movie", "电影"], ["tv", "剧集"]].map(([value, label]) => <button key={value} className={kind === value ? "active" : ""} onClick={() => { setKind(value); setPages({}); saveDiscoveryState(`kind:${stateKey}`, value); saveDiscoveryState(`pages:${stateKey}`, {}); }}>{label}</button>)}</div>}
    {(busy || query.isLoading) && <Loading />}
    {(error || query.error || job.error) && <div role="alert" className="source-error"><span>{error || query.error?.message || job.error?.message}</span><Button variant="outline" size="sm" onClick={() => { setError(""); saveDiscoveryState(`job:${stateKey}`, null); job.refetch(); }}>重试</Button></div>}
    {groups.map(group => { const items = group.items.filter((item: Row) => !kind || item.kind === kind); const page = Math.min(pages[group.id] || 1, Math.max(1, Math.ceil(items.length / 20))); return <section className="source-section" key={group.id}><div className="section-title"><h3>{group.name}</h3><span>{["queued", "running"].includes(group.state) ? "搜索中…" : `${items.length} 个结果`}</span></div>
      {group.error && <div className="source-error"><span>{group.error}</span><Button size="sm" variant="outline" disabled={["queued", "running"].includes(query.data?.state)} onClick={async () => { try { await post(`/resources/search/${id}/retry`, { source_id: group.id }); query.refetch(); } catch (e) { setError((e as Error).message); } }}>重试</Button></div>}
      <div className={renderCard ? "poster-grid discovery-grid" : "source-card-grid"}>{items.slice((page - 1) * 20, page * 20).map((item: Row, index: number) => {
        const source = { ...item, rule_id: group.rule_id, rule_name: group.name };
        return renderCard ? renderCard(source) :
          <button type="button" className="source-card" key={item.source || index} onClick={() => onSelect(source)}><Poster title={item.title} url={item.poster} /><strong>{item.title}</strong></button>;
      })}</div>
      <Pagination page={page} total={items.length} onChange={next => { const value = { ...pages, [group.id]: next }; setPages(value); saveDiscoveryState(`pages:${stateKey}`, value); }} />
      {group.state === "completed" && !items.length && <p className="muted">暂无结果</p>}
    </section>; })}
    {!busy && id && query.data && !groups.length && <Empty title="暂无来源" description="请在设置中添加来源。" />}
  </section>;
}
