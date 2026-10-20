import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, post, put, pageItems, workPagination, type Row, type WorkPage } from "../api";
import { Button } from "./ui/button";
import { CheckBox, Empty, ErrorState, Field, Loading, PageHead, useAction } from "./shared";
import { Pagination } from "./pagination";
import { TaskGroups } from "./task-groups";

const states: Record<string, string> = { queued: "等待处理", running: "处理中", completed: "已完成", failed: "处理失败", cancelled: "已取消" };

export function UpscaleTasks({ workId }: { workId?: string }) {
  const [page, setPage] = useState(1);
  const [seasonPages, setSeasonPages] = useState<Record<string, number>>({});
  const [status, setStatus] = useState("");
  const query = useQuery({ queryKey: ["upscale-tasks", workId, page, status, seasonPages],
    queryFn: ({ signal }) => api<WorkPage | Row[]>(`/upscale/tasks?page=${page}&status=${status}&season_pages=${encodeURIComponent(JSON.stringify(seasonPages))}${workId ? `&work_id=${workId}` : ""}`, { signal }),
    placeholderData: previous => previous,
    refetchInterval: query => pageItems(query.state.data).some(t => ["queued", "running"].includes(t.state)) ? 3000 : 15000 });
  const { run, busy } = useAction(["upscale-tasks", "work", "files", "works", "summary"]);
  const [selected, setSelected] = useState<string[]>([]);
  const rows = pageItems(query.data).filter(t => !status || t.state === status);
  const selectedRows = useRef(new Map<string, Row>());
  rows.forEach(row => selectedRows.current.set(row.id, row));
  for (const id of selectedRows.current.keys()) if (!selected.includes(id) && !rows.some(row => row.id === id)) selectedRows.current.delete(id);
  const chosen = selected.map(id => selectedRows.current.get(id)).filter((row): row is Row => !!row);
  const supports = (task: Row, action: string) => action === "retry" ? task.state === "failed" : action === "cancel" ? ["queued", "running", "failed"].includes(task.state) : ["completed", "cancelled", "failed"].includes(task.state);
  async function batch(action: string) {
    await run(async () => {
      const targets = chosen.filter(t => supports(t, action));
      if (!targets.length) throw new Error("所选任务不支持此操作");
      const results = await Promise.allSettled(targets.map(t => post(action === "retry" ? `/jobs/${t.id}/retry` : `/upscale/tasks/${t.id}/${action}`)));
      setSelected([]);
      const errors = results.filter(r => r.status === "rejected");
      if (errors.length) { void query.refetch(); throw new Error(`${errors.length} 项失败，请查看任务后重试`); }
    }, "已处理");
  }
  if (query.error) return <ErrorState error={query.error} />;
  if (!query.data) return <Loading />;
  return <><div className="tabs">{[["", "全部"], ...Object.entries(states)].map(([key, label]) => <button key={key} className={status === key ? "active" : ""} onClick={() => { setStatus(key); setPage(1); setSeasonPages({}); setSelected([]); }}>{label}</button>)}</div>
    {!!rows.length && <div className="selection-bar"><CheckBox label={`已选 ${selected.length} 项`} checked={rows.every(t => selected.includes(t.id))} indeterminate={rows.some(t => selected.includes(t.id)) && !rows.every(t => selected.includes(t.id))} onChange={on => setSelected(current => on ? [...new Set([...current, ...rows.map(t => t.id)])] : current.filter(id => !rows.some(t => t.id === id)))} />
      <div className="toolbar-actions">{[["retry", "重试"], ["cancel", "取消"], ["cleanup", "清理"]].map(([action, label]) => <Button key={action} size="sm" variant="outline" disabled={busy || !chosen.some(t => supports(t, action))} onClick={() => batch(action)}>{label}</Button>)}</div></div>}
    {!rows.length && <Empty title="暂无超分任务" description="" />}
    <div className="upscale-tasks"><TaskGroups key={status} rows={rows} pagination={workPagination(query.data, setPage)}
      onSeasonPage={(key, page) => setSeasonPages(current => ({ ...current, [key]: page }))}
      loadSelection={async (workId, season) => {
        const items = await api<Row[]>(`/upscale/tasks/selection?work_id=${encodeURIComponent(workId || "")}&status=${status}${season === undefined ? "" : `&season=${season ?? "none"}`}`);
        items.forEach(item => selectedRows.current.set(item.id, item));
        return items;
      }}
      selected={selected} onSelection={setSelected} render={task => <div className="upscale-task" key={task.id}>
    <CheckBox label="" ariaLabel={`选择 ${task.name}`} checked={selected.includes(task.id)} onChange={on => setSelected(on ? [...selected, task.id] : selected.filter(id => id !== task.id))} />
    <div className="upscale-task-content"><strong>{task.name}</strong><small>{states[task.state] || task.state} · 目标 {task.height}p · {task.message}</small>
      <progress aria-label={`${task.name} 超分进度`} value={task.progress} max={1} /></div>
    {task.state === "failed" && <Button variant="outline" disabled={busy} onClick={() => run(() => post(`/jobs/${task.id}/retry`), "已加入重试队列")}>重试</Button>}
    {["queued", "running", "failed"].includes(task.state) && <Button variant="ghost" disabled={busy || task.cancel_requested} onClick={() => run(() => post(`/upscale/tasks/${task.id}/cancel`), "已提交取消")}>{task.cancel_requested ? "正在取消" : "取消"}</Button>}
    {["completed", "cancelled", "failed"].includes(task.state) && <Button variant="ghost" disabled={busy} onClick={() => run(() => post(`/upscale/tasks/${task.id}/cleanup`), "已清理")}>清理</Button>}
  </div>} /></div></>;
}

export function UpscalePage() { return <><PageHead title="超分" description="" /><UpscaleTasks /></>; }

export function UpscaleSettings() {
  const query = useQuery({ queryKey: ["upscale-settings"], queryFn: ({ signal }) => api<Row>("/upscale/settings", { signal }) });
  const [draft, setDraft] = useState<Row>({ url: "", token: "", height: 1080, automatic: false });
  const [status, setStatus] = useState("");
  const { run, busy } = useAction(["upscale-settings"]);
  useEffect(() => { if (query.data) setDraft({ ...query.data, token: "" }); }, [query.data]);
  if (query.error) return <ErrorState error={query.error} />;
  return <section className="settings-panel">
    <div className="section-title"><h2>AI 超分</h2></div>
    <div className="form-grid">
      <Field label="台式机节点地址" hint="NAS 连接台式机的局域网地址，例如 http://192.168.1.100:8091"><input value={draft.url} onChange={e => setDraft({ ...draft, url: e.target.value })} placeholder="http://192.168.1.100:8091" /></Field>
      <Field label="节点令牌" hint={draft.configured ? "已保存，留空保持不变" : "填写台式机启动脚本生成的令牌"}><input type="password" autoComplete="new-password" value={draft.token} onChange={e => setDraft({ ...draft, token: e.target.value })} /></Field>
      <Field label="目标分辨率"><select value={draft.height} onChange={e => setDraft({ ...draft, height: Number(e.target.value) })}>{[720, 1080, 1440, 2160].map(h => <option key={h} value={h}>{h}p{h === 1080 ? "（推荐）" : ""}</option>)}</select></Field>
    </div>
    <CheckBox checked={draft.automatic} onChange={automatic => setDraft({ ...draft, automatic })} label="网站视频下载归档后，自动超分低于目标分辨率的新文件" />
    <div className="detail-actions"><Button disabled={busy} onClick={() => run(() => put("/upscale/settings", draft), "超分设置已保存")}>保存设置</Button>
      <Button variant="outline" disabled={busy} onClick={() => { setStatus(""); run(async () => { const result = await post<Row>("/upscale/test", draft); setStatus(`连接正常 · ${result.engine}`); }, "节点连接正常"); }}>测试连接</Button></div>
    {status && <p role="status">{status}</p>}
  </section>;
}

export function WorkUpscale({ work, onSubmitted }: { work: Row; onSubmitted?: () => void }) {
  const [selected, setSelected] = useState<string[]>([]);
  const { run, busy } = useAction(["upscale-tasks", "summary"]);
  const config = useQuery({ queryKey: ["upscale-settings"], queryFn: ({ signal }) => api<Row>("/upscale/settings", { signal }) });
  const [page, setPage] = useState(1);
  const tasks = useQuery({ queryKey: ["upscale-tasks", work.id], queryFn: ({ signal }) => api<Row[]>(`/upscale/tasks?work_id=${work.id}`, { signal }), refetchInterval: 3000 });
  const files: Row[] = work.files;
  const height = config.data?.height || 1080;
  const resolution = (file: Row) => file.media_info?.streams?.find((s: Row) => s.codec_type === "video");
  const reason = (f: Row) => !["matched", "organized"].includes(f.state) ? "文件未就绪" : !/\.(mp4|mkv)$/i.test(f.path) ? "封装不支持" : tasks.data?.some(t => t.file_id === f.id && ["queued", "running"].includes(t.state)) ? "处理中" : (resolution(f)?.height || 0) >= height ? "已达到目标" : "";
  const eligible = files.filter(f => !reason(f));
  const groups = [...new Set(files.map(f => f.season))].sort((a, b) => (a ?? -1) - (b ?? -1));
  function toggle(ids: string[], on: boolean) { setSelected(current => on ? [...new Set([...current, ...ids])] : current.filter(id => !ids.includes(id))); }
  return <div className="upscale-selection">
    <p>目标 <strong>{height}p</strong> · 完成后替换原片</p>
    {!config.data?.configured && <p>请先到 <Link to="/settings?section=upscale">设置 → AI 超分</Link> 连接台式机节点。</p>}
    {!files.length ? <Empty title="暂无可超分文件" description="" /> : <>
      <div className="episode-toolbar"><CheckBox label="全选作品中可超分的集数" checked={eligible.length > 0 && eligible.every(f => selected.includes(f.id))} indeterminate={selected.length > 0 && !eligible.every(f => selected.includes(f.id))} onChange={on => toggle(eligible.map(f => f.id), on)} />
        </div>
      {groups.map(season => { const group = files.filter(f => f.season === season); const ids = group.filter(f => eligible.includes(f)).map(f => f.id); return <section key={String(season)} className="upscale-season">
        <CheckBox label={season == null ? (work.kind === "movie" ? "电影" : "未分季") : season === 0 ? "特别篇" : `第 ${season} 季`} checked={ids.length > 0 && ids.every(id => selected.includes(id))} indeterminate={ids.some(id => selected.includes(id)) && !ids.every(id => selected.includes(id))} onChange={on => toggle(ids, on)} />
        <div className="episode-grid">{group.filter(f => files.slice((page - 1) * 20, page * 20).includes(f)).map(file => { const video = resolution(file); const enabled = eligible.includes(file); return <label key={file.id} className={`episode ${selected.includes(file.id) ? "episode-collected" : ""}`}>
          <input type="checkbox" checked={selected.includes(file.id)} disabled={!enabled} onChange={e => toggle([file.id], e.target.checked)} />
          <strong>{file.episode == null ? work.title : `第 ${file.episode}${file.episode_end && file.episode_end !== file.episode ? `–${file.episode_end}` : ""} 集`}</strong>
          <small>{video ? `${video.width} × ${video.height}` : "执行时检测分辨率"}</small>{!enabled && <small>{reason(file)}</small>}
        </label>; })}</div>
      </section>; })}
    </>}
    <Pagination page={page} total={files.length} onChange={setPage} />
    <div className="dialog-footer organization-preview-footer"><Button disabled={busy || !selected.length || !config.data?.configured} onClick={async () => { const result = await run(() => post<Row>("/upscale/tasks", { work_id: work.id, file_ids: selected }), "已提交超分"); if (result) onSubmitted?.(); }}>确认</Button></div>
  </div>;
}
