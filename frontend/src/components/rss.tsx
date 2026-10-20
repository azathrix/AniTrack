import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, post, put, type Row } from "../api";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";
import { Empty, ErrorState, Field, Loading, useAction } from "./shared";
import { Pagination } from "./pagination";
import { MatchDialog } from "./dialogs";

export function RssSubscriptions() {
  const query = useQuery({ queryKey: ["rss-feeds"], queryFn: ({ signal }) => api<Row[]>("/rss/feeds", { signal }), refetchInterval: 10000 });
  const pending = useQuery({ queryKey: ["rss-entries"], queryFn: ({ signal }) => api<Row[]>("/rss/entries", { signal }), refetchInterval: 10000 });
  const { data: libraries = [] } = useQuery({ queryKey: ["libraries"], queryFn: ({ signal }) => api<Row[]>("/libraries", { signal }) });
  const { data: downloaders = [] } = useQuery({ queryKey: ["downloaders"], queryFn: ({ signal }) => api<Row[]>("/downloaders", { signal }) });
  const { data: works = [] } = useQuery({ queryKey: ["works"], queryFn: ({ signal }) => api<Row[]>("/works", { signal }) });
  const [form, setForm] = useState<Row | null>(null), [entry, setEntry] = useState<Row | null>(null), [page, setPage] = useState(1), [tab, setTab] = useState("feeds");
  const { run, busy } = useAction(["rss-feeds", "rss-entries", "downloads", "summary", "works"]);
  const [createWork, setCreateWork] = useState(false);
  const rows = tab === "feeds" ? query.data || [] : pending.data || [];
  return <section><div className="section-toolbar"><div className="tabs"><button className={tab === "feeds" ? "active" : ""} onClick={() => { setTab("feeds"); setPage(1); }}>订阅</button><button className={tab === "entries" ? "active" : ""} onClick={() => { setTab("entries"); setPage(1); }}>待处理 {pending.data?.length || ""}</button></div><Button onClick={() => setForm({ name: "", url: "", automatic: true, library_id: "", downloader_id: "", include: "", exclude: "" })}>添加 RSS</Button></div>
    {(query.isLoading || pending.isLoading) ? <Loading /> : (query.error || pending.error) ? <ErrorState error={query.error || pending.error} /> : !rows.length ? <Empty title="暂无记录" description="" /> : <div className="panel">{rows.slice((page - 1) * 20, page * 20).map(item => <div className="resource-row" key={item.id}><div><strong>{item.name || item.title}</strong><small>{item.error || (tab === "feeds" ? item.automatic ? "已启用" : "未启用自动下载" : item.state)}</small></div>{tab === "feeds" ? <><Button size="sm" variant="outline" disabled={busy} onClick={() => run(() => post(`/feeds/${item.id}/refresh`), "已提交检查")}>检查</Button><Button size="sm" variant="ghost" onClick={() => setForm(item)}>设置</Button></> : <Button size="sm" variant="outline" onClick={() => setEntry({ ...item, work_id: item.work_id || "", season: item.season ?? 1, episode: item.episode ?? "" })}>匹配</Button>}</div>)}</div>}
    <Pagination page={page} total={rows.length} onChange={setPage} />
    {form && <Dialog title="RSS" open onClose={() => setForm(null)}><form className="form-stack" onSubmit={async e => { e.preventDefault(); const result = await run(async () => { let id = form.id; if (!id) { const feed = await post<Row>("/feeds", { name: form.name, url: form.url }); id = feed.id; setForm({ ...form, id }); } else await put(`/feeds/${id}`, { name: form.name, url: form.url }); return put(`/rss/feeds/${id}`, form); }, "已保存"); if (result) setForm(null); }}>
      {[["name", "名称"], ["url", "RSS 地址"], ["include", "包含关键词"], ["exclude", "排除关键词"]].map(([key, label]) => <Field key={key} label={label}><input required={["name", "url"].includes(key)} value={form[key] || ""} onChange={e => setForm({ ...form, [key]: e.target.value })} /></Field>)}
      <Field label="媒体库"><select required value={form.library_id || ""} onChange={e => setForm({ ...form, library_id: e.target.value })}><option value="">选择媒体库</option>{libraries.map(l => <option key={l.id} value={l.id}>{l.name}</option>)}</select></Field>
      <Field label="下载器"><select required value={form.downloader_id || ""} onChange={e => setForm({ ...form, downloader_id: e.target.value })}><option value="">选择下载器</option>{downloaders.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}</select></Field>
      <label><input type="checkbox" checked={!!form.automatic} onChange={e => setForm({ ...form, automatic: e.target.checked })} /> 自动下载</label><div className="dialog-footer"><Button disabled={busy}>保存</Button></div>
    </form></Dialog>}
    {entry && <Dialog title="匹配" open onClose={() => setEntry(null)}><form className="form-stack" onSubmit={async e => { e.preventDefault(); const result = await run(() => post(`/rss/entries/${entry.id}/match`, entry), "已处理"); if (result) setEntry(null); }}><p>{entry.title}</p><Field label="作品"><select required value={entry.work_id} onChange={e => setEntry({ ...entry, work_id: e.target.value })}><option value="">选择作品</option>{works.map(w => <option key={w.id} value={w.id}>{w.title}</option>)}</select></Field><Button type="button" variant="ghost" onClick={() => setCreateWork(true)}>添加作品</Button>{[["season", "季"], ["episode", "集"]].map(([key, label]) => <Field key={key} label={label}><input required type="number" min="0" value={entry[key]} onChange={e => setEntry({ ...entry, [key]: e.target.value })} /></Field>)}<div className="dialog-footer"><Button disabled={busy}>确认</Button></div></form></Dialog>}
    {createWork && <MatchDialog files={[]} onClose={() => setCreateWork(false)} />}
  </section>;
}
