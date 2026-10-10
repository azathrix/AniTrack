import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, post, type Row } from "../api";
import { Button } from "./ui/button";
import { Empty, Loading, Poster } from "./shared";

export function SourceSearch({ title, onSelect }: { title: string; onSelect: (source: Row) => void }) {
  const [q, setQ] = useState(title), [id, setId] = useState(""), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const generation = useRef(0);
  async function search(query: string) {
    if (!query.trim()) return;
    const current = ++generation.current;
    setBusy(true); setError(""); setId("");
    try { const job = await post<Row>("/resources/search", { q: query }); if (current === generation.current) setId(job.id); }
    catch (e) { if (current === generation.current) setError((e as Error).message); }
    finally { if (current === generation.current) setBusy(false); }
  }
  useEffect(() => { const timer = setTimeout(() => search(title), 0); return () => { ++generation.current; clearTimeout(timer); }; }, [title]);
  const query = useQuery({ queryKey: ["source-picker", id], queryFn: () => api<Row>(`/resources/search/${id}`), enabled: !!id,
    refetchInterval: query => ["queued", "running"].includes(query.state.data?.state) ? 1000 : false });
  const groups: Row[] = query.data?.result?.groups?.filter((g: Row) => g.kind === "kazumi") || [];
  return <section className="source-search">
    <form className="search-toolbar" onSubmit={e => { e.preventDefault(); search(q); }}><input aria-label="搜索来源" placeholder="作品名" value={q} onChange={e => setQ(e.target.value)} /><Button disabled={busy}>搜索</Button></form>
    {(busy || query.isLoading) && <Loading />}
    {(error || query.error) && <p role="alert" className="form-error">{error || query.error?.message}</p>}
    {groups.map(group => <section className="source-section" key={group.id}><div className="section-title"><h3>{group.name}</h3><span>{["queued", "running"].includes(group.state) ? "搜索中…" : `${group.items.length} 个结果`}</span></div>
      {group.error && <div className="source-error"><span>{group.error}</span><Button size="sm" variant="outline" disabled={["queued", "running"].includes(query.data?.state)} onClick={async () => { try { await post(`/resources/search/${id}/retry`, { source_id: group.id }); query.refetch(); } catch (e) { setError((e as Error).message); } }}>重试</Button></div>}
      <div className="source-card-grid">{group.items.map((item: Row, index: number) => <button type="button" className="source-card" key={item.source || index} onClick={() => onSelect({ ...item, rule_id: group.rule_id, rule_name: group.name })}><Poster title={item.title} url={item.poster} /><strong>{item.title}</strong></button>)}</div>
      {group.state === "completed" && !group.items.length && <p className="muted">暂无结果</p>}
    </section>)}
    {!busy && id && query.data && !groups.length && <Empty title="暂无来源" description="请在设置中添加来源。" />}
  </section>;
}
