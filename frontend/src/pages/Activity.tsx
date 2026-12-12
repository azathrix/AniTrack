import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  ChevronRight,
  Download,
  FileVideo,
  Pause,
  Play,
  Plus,
  RefreshCw,
  Search,
  Settings2,
  X,
} from "lucide-react";
import { api, post, put, pageItems, workPagination, type Row, type WorkPage } from "../api";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { DownloadForm, SubscriptionForm } from "../components/dialogs";
import { WebsiteSubscriptionForm } from "../components/resource-browser";
import {
  Badge,
  CheckBox,
  Empty,
  ErrorState,
  Field,
  Loading,
  PageHead,
  Poster,
  useAction,
} from "../components/shared";
import { bytes, date } from "../lib/utils";
import { Pagination } from "../components/pagination";
import { TaskGroups } from "../components/task-groups";
import { TrackingDetails } from "./Attention";
import { RssSubscriptions } from "../components/rss";

export function SubscriptionsPage({
  onOpen,
}: {
  onOpen: (id: string, season?:number, complete?:boolean) => void;
}) {
  const [params,setParams]=useSearchParams();
  const query = useQuery({
      queryKey: ["subscriptions"],
      queryFn: ({ signal }) => api<Row[]>("/subscriptions", { signal }),
      refetchInterval: 10000,
    }),
    [edit, setEdit] = useState<Row | null>(null),
    [preview, setPreview] = useState<Row[] | null>(null),
    [kind, setKind] = useState(params.get("kind")==="rss" ? "rss" : "kazumi"),
    [search, setSearch] = useState(""),
    [page, setPage] = useState(1),
    [previewPage, setPreviewPage] = useState(1),
    { run, busy } = useAction(["subscriptions", "work", "works", "downloads", "summary"]);
  const requested=params.get("subscription");
  const isCancelled = (item: Row) => item.cancelled ?? (!item.enabled && !item.completed);
  const visible = (query.data || []).filter(item => (!requested || requested===item.id) && (kind === "rss" ? item.kind === "rss" : item.kind === "kazumi" && (kind === "cancelled" ? isCancelled(item) : !isCancelled(item) && (kind === "completed" ? item.completed : !item.completed && item.enabled))) && item.work?.title.includes(search));
  const currentPage = Math.min(page, Math.max(1, Math.ceil(visible.length / 20)));
  async function toggle(item: Row) {
    await run(
      () =>
        !isCancelled(item) ? post(`/subscriptions/${item.id}/cancel`) : put(`/subscriptions/${item.id}`, { ...item, enabled: true }),
      !isCancelled(item) ? "已取消追番" : "已恢复追番",
    );
  }
  return (
    <>
      <PageHead
        title="追番"
        description=""

      />
      <div className="section-toolbar"><div className="tabs">{[["kazumi", "追番"], ["completed", "已完结"], ["cancelled", "已取消"], ["rss", "RSS"]].map(([key, label]) => <button key={key} className={kind === key ? "active" : ""} onClick={() => { setKind(key); setPage(1); }}>{label}</button>)}</div><input aria-label="搜索追番" placeholder="搜索" value={search} onChange={e => { setSearch(e.target.value); setPage(1); }} /></div>
      {requested && <Button variant="ghost" onClick={()=>setParams({})}>查看全部追番</Button>}
      {kind === "rss" && <RssSubscriptions />}
      {(kind !== "rss" || visible.length > 0) && (query.isLoading ? (
        <Loading />
      ) : query.error ? (
        <ErrorState error={query.error} />
      ) : !visible.length ? (
        <Empty
          title="暂无追番"
          description=""
          icon="sparkles"
        />
      ) : (
        <div className="subscription-grid">
          {visible.slice((currentPage - 1) * 20, currentPage * 20).map((item) => (
            <article className="subscription-card" key={item.id}>
              <div className="subscription-top">
                <button onClick={() => onOpen(item.work_id)}>
                  <Poster title={item.work.title} url={item.work.poster} />
                </button>
                <div>
                  <div className="section-title">
                    <Badge state={isCancelled(item) ? "paused" : item.completed ? "completed" : "downloading"}>
                      {isCancelled(item) ? "已取消" : item.completed ? "已完结" : "正在追番"}
                    </Badge>
                    <button
                      className="icon-action"
                      aria-label={item.tracking?.error ? "更换来源" : "编辑追番"}
                      onClick={() => setEdit(item)}
                    >
                      {item.tracking?.error ? "换源" : <Settings2 size={18} />}
                    </button>
                  </div>
                  <button
                    className="text-button"
                    onClick={() => onOpen(item.work_id)}
                  >
                    <h3>{item.work.title}</h3>
                  </button>
                  <p>
                    {item.kind === "kazumi" ? "追番" : "RSS"} · 第 {item.season} 季 · {item.schedule_kind === "daily" ? `每天 00:00 (${item.timezone})` : `每 ${item.interval_minutes} 分钟`}
                  </p>
                  <div className="subscription-progress">
                    <strong>
                      {item.season_collected ?? item.work.collected}
                      <small> / {(item.season_total ?? item.work.total) || "?"} 集</small>
                    </strong>
                    <span>已收录</span>
                  </div>
                  <div className="progress-track">
                    <i
                      style={{
                        width: `${item.season_total ? Math.min(100, (item.season_collected / item.season_total) * 100) : 0}%`,
                      }}
                    />
                  </div>
                </div>
              </div>
              <div className="subscription-info">
                <span>
                  最近检查<strong>{date(item.last_checked)}</strong>
                </span>
                <span>
                  下次检查
                  <strong>
                    {item.enabled ? date(item.next_check, item.timezone) : "—"}
                  </strong>
                </span>
                <p>{item.tracking?.latest != null && `来源更新至第 ${item.tracking.latest} 集 · `}{item.last_result}</p>
                {item.kind==="kazumi" && <TrackingDetails item={item} open={onOpen}/>}
              </div>
              <footer>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={async () => {
                    const data = await run(
                      () => api(`/subscriptions/${item.id}/preview`),
                      "",
                    );
                    if (data) { setPreview(data); setPreviewPage(1); }
                  }}
                >
                  <Search size={15} />
                  预览
                </Button>
                <div>
                  {(!isCancelled(item) || !item.completed) && <Button
                    variant="ghost"
                    size="sm"
                    disabled={busy}
                    onClick={() => toggle(item)}
                  >
                    {isCancelled(item) ? "恢复追番" : "取消追番"}
                  </Button>}
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={busy || !item.enabled}
                    onClick={() =>
                      run(
                        () => post(`/subscriptions/${item.id}/check`),
                        "已提交追番检查",
                      )
                    }
                  >
                    立即检查
                  </Button>
                </div>
              </footer>
            </article>
          ))}
        </div>
      ))}
      <Pagination page={page} total={visible.length} onChange={setPage} />
      {edit?.kind === "kazumi" ? <WebsiteSubscriptionForm item={edit} onClose={() => setEdit(null)} /> : edit && (
        <SubscriptionForm
          work={edit.work}
          initial={edit}
          onClose={() => setEdit(null)}
        />
      )}
      <Dialog
        title="预览"
        description=""
        open={preview !== null}
        onClose={() => setPreview(null)}
        wide
      >
        <div className="resource-list">
          {preview?.slice((previewPage - 1) * 20, previewPage * 20).map((r: Row) => (
            <div className="resource-row" key={r.resource_id || r.id}>
              <FileVideo size={18} />
              <div>
                <strong>{r.title}</strong>
                <small>{r.reason}</small>
              </div>
              <Badge state={r.accepted ? "collected" : "neutral"}>
                {r.accepted ? "符合规则" : "已排除"}
              </Badge>
            </div>
          ))}
          {!preview?.length && (
            <Empty
              title="还没有可匹配的条目"
              description="请检查来源或手动检查更新后重试。"
            />
          )}
        </div>
        <Pagination page={previewPage} total={preview?.length || 0} onChange={setPreviewPage} />
      </Dialog>
    </>
  );
}

export function DownloadsPage() {
  const [params, setParams] = useSearchParams();
  const requestedTask = params.get("task");
  const [seasonPages, setSeasonPages] = useState<Record<string, number>>({});
  const [add, setAdd] = useState(false),
    [editDownload, setEditDownload] = useState<Row | null>(null),
    [status, setStatus] = useState(""),
    [scope, setScope] = useState("managed"),
    [selected, setSelected] = useState<Row | null>(null),
    [remoteFiles, setRemoteFiles] = useState<Row[]>([]),
    [selectedFiles, setSelectedFiles] = useState<number[]>([]),
    [adopt, setAdopt] = useState<Row | null>(null),
    [page, setPage] = useState(1),
    [selection, setSelection] = useState<string[]>([]),
    [batchErrors, setBatchErrors] = useState<Row[]>([]),
    [library, setLibrary] = useState(""),
    { run, busy } = useAction(["downloads", "download-detail", "remote-tasks", "files", "organization", "work", "works", "summary"]);
  const query = useQuery({
      queryKey: ["downloads", page, status, seasonPages],
      queryFn: ({ signal }) => api<WorkPage | Row[]>(`/downloads?page=${page}&status=${status}&season_pages=${encodeURIComponent(JSON.stringify(seasonPages))}`, { signal }),
      placeholderData: previous => previous,
      refetchInterval: query => pageItems(query.state.data).some(t => ["queued", "resolving", "downloading", "pausing", "archiving"].includes(t.state)) ? 3000 : 15000,
      enabled: scope === "managed",
    }),
    { data: downloaders = [] } = useQuery({
      queryKey: ["downloaders"],
      queryFn: ({ signal }) => api<Row[]>("/downloaders", { signal }),
    }),
    { data: libraries = [] } = useQuery({
      queryKey: ["libraries"],
      queryFn: ({ signal }) => api<Row[]>("/libraries", { signal }),
    });
  const remote = useQuery({
    queryKey: ["remote-tasks", scope],
    queryFn: ({ signal }) => api<Row[]>(`/downloaders/${scope}/tasks`, { signal }),
    enabled: scope !== "managed",
    refetchInterval: 5000,
  });
  const managed = scope === "managed",
    items = managed ? pageItems(query.data) : remote.data || [],
    visible = items.filter((i) => !status || i.state === status || (status === "downloading" && i.state === "resolving") || (status === "paused" && i.state === "pausing")),
    error = managed ? query.error : remote.error,
    loading = managed ? query.isLoading : remote.isLoading;
  const taskDetail = useQuery({ queryKey: ["download-detail", selected?.id],
    queryFn: ({ signal }) => api<Row>(`/downloads/${selected!.id}`, { signal }), enabled: managed && !!selected,
    refetchInterval: managed && selected ? 3000 : false });
  useEffect(() => {
    if (!requestedTask) return;
    setScope("managed"); setSelected({ id: requestedTask, loadFiles: true }); setRemoteFiles([]); setSelectedFiles([]);
    setParams(previous => { const next = new URLSearchParams(previous); next.delete("task"); return next; }, { replace: true });
  }, [requestedTask, setParams]);
  useEffect(() => {
    const task = taskDetail.data;
    if (selected?.loadFiles && task && task.id === selected.id) void detail(task);
  }, [selected?.loadFiles, selected?.id, taskDetail.data]);
  const selectedTask = selected && { ...selected, ...(managed ? taskDetail.data : {}) };
  const sourceInfo = selectedTask?.source_info;
  const canAct = (item: Row, operation: string) => managed ? item.actions?.includes(operation) :
    item.progress < 1 && (operation === "pause" ? ["queued", "downloading", "seeding"].includes(item.state) : operation === "resume" ? item.state === "paused" : operation === "cancel");
  const batchAvailable = (operation: string) => selection.some(id => {
    const item = items.find(t => t.id === id);
    return !item || canAct(item, operation);
  });
  const errorCounts = batchErrors.reduce<Record<string, number>>((counts, result) => {
    counts[result.error] = (counts[result.error] || 0) + 1;
    return counts;
  }, {});
  async function batch(action: string) {
    const result = await run(() => post<Row>("/downloads/batch", { ids: selection, action }), "已处理");
    if (result) { setBatchErrors(result.results.filter((r: Row) => !r.ok)); setSelection([]); }
  }
  async function action(item: Row, action: string) {
    await run(
      () =>
        managed
          ? post(`/downloads/${item.id}/action`, { action })
          : post(
              `/downloaders/${scope}/tasks/${item.id}/${action === "cancel" ? "remove" : action}`,
            ),
      action === "cancel" ? "已移除下载任务，文件保留" : "操作已提交",
    );
  }
  async function detail(item: Row) {
    setSelected(item);
    setRemoteFiles([]);
    const downloader = managed ? item.downloader_id : scope,
      id = managed ? item.remote_id : item.id;
    if (downloader && id) {
      const data = await run(
        () => api<Row[]>(`/downloaders/${downloader}/tasks/${id}/files`),
        "", [],
      );
      if (data) {
        setRemoteFiles(data);
        setSelectedFiles(data.filter((f) => f.selected).map((f) => f.index));
      }
    }
  }
  async function editTask(item: Row) {
    const data = await run(() => api<Row>(`/downloads/${item.id}`), "", []);
    if (data) {
      setSelected(null);
      setEditDownload({ ...data, downloader_id: data.downloader_id || "",
        library_id: data.library_id || "", season: data.season ?? "",
        episode: data.episode ?? "", episode_end: data.episode_end ?? "",
        resource_type: data.resource_type || "auto" });
    }
  }
  const canEdit = (item: Row) => managed && ["failed", "cancelled"].includes(item.state) &&
    !item.details?.file_ids?.length && item.progress < 1;
  const canSelect = (item: Row) => item.state === "paused" && item.progress < 1;
  async function cleanup(item: Row) {
    const result = await run(() => post(`/downloads/${item.id}/cleanup`), "任务已清理，下载文件保留");
    if (result) setSelected(null);
  }
  const active = items.filter((i) => i.state === "downloading"),
    summary = managed && query.data && !Array.isArray(query.data) ? query.data.summary : undefined,
    speed = summary?.speed ?? active.reduce((sum, i) => sum + (i.speed || 0), 0);
  return (
    <>
      <PageHead
        title="下载"
        description=""
        actions={
          <>
            <Button
              variant="outline"
              disabled={busy}
              onClick={() =>
                run(() => post("/downloads/sync"), "已提交状态同步")
              }
            >
              <RefreshCw size={16} />
              同步状态
            </Button>
            <Button onClick={() => setAdd(true)}>
              <Plus size={17} />
              添加下载
            </Button>
          </>
        }
      />
      <div className="download-stats">
        <div>
          <span className="stat-icon">
            <Download size={20} />
          </span>
          <div>
            <small>当前下载速度</small>
            <strong>
              {bytes(speed)}
              <em>/s</em>
            </strong>
          </div>
        </div>
        <div>
          <span className="stat-icon violet">
            <FileVideo size={20} />
          </span>
          <div>
            <small>正在下载</small>
            <strong>
              {summary?.downloading ?? active.length}
              <em>项任务</em>
            </strong>
          </div>
        </div>
        <div>
          <span className="stat-icon amber">
            <Settings2 size={20} />
          </span>
          <div>
            <small>已接入下载器</small>
            <strong>
              {downloaders.length}
              <em>个实例</em>
            </strong>
          </div>
        </div>
      </div>
      <div className="section-toolbar">
        <div className="tabs">
          {[
            ["", "全部"],
            ["queued", "排队中"],
            ["downloading", "下载中"],
            ["paused", "已暂停"],
            ["awaiting_approval", "待归档"],
            ["archived", "已归档"],
            ["failed", "失败"],
          ].map(([key, label]) => (
            <button
              key={key}
              className={status === key ? "active" : ""}
              onClick={() => { setStatus(key); setPage(1); setSeasonPages({}); setSelection([]); }}
            >
              {label}
            </button>
          ))}
        </div>
        <select
          aria-label="任务范围"
          value={scope}
          onChange={(e) => {
            setScope(e.target.value);
            setPage(1); setSeasonPages({}); setSelection([]);
            setStatus("");
          }}
        >
          <option value="managed">AniTrack 管理的任务</option>
          {downloaders.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name} · 全部任务
            </option>
          ))}
        </select>
      </div>
      {!managed && (
        <div className="callout">
          接管的任务完成后进入整理。
        </div>
      )}
      {managed && !!visible.length && <div className="selection-bar"><CheckBox label={`已选 ${selection.length} 项`} checked={visible.every(t => selection.includes(t.id))} indeterminate={visible.some(t => selection.includes(t.id)) && !visible.every(t => selection.includes(t.id))} onChange={on => setSelection(current => on ? [...new Set([...current, ...visible.map(t => t.id)])] : current.filter(id => !visible.some(t => t.id === id)))} /><div className="toolbar-actions">{[["retry", "重试"], ["pause", "暂停"], ["resume", "继续"], ["cancel", "取消"], ["cleanup", "清理"]].map(([action, label]) => <Button key={action} size="sm" variant="outline" disabled={busy || !batchAvailable(action)} onClick={() => batch(action)}>{label}</Button>)}</div></div>}
      {!!batchErrors.length && <div role="alert" className="form-error">{Object.entries(errorCounts).map(([error, count]) => <p key={error}>{error}{count > 1 ? `（${count} 项）` : ""}</p>)}</div>}
      {loading ? (
        <Loading />
      ) : error ? (
        <ErrorState error={error} />
      ) : !visible.length ? (
        <Empty
          title="暂无下载"
          description=""
        />
      ) : (
        <div className="download-list">
          <TaskGroups key={`${scope}:${status}`} rows={visible} pagination={managed ? workPagination(query.data, setPage) : undefined}
            onSeasonPage={(key, page) => setSeasonPages(current => ({ ...current, [key]: page }))}
            loadSelection={(workId, season) => api<Row[]>(`/downloads/selection?work_id=${encodeURIComponent(workId || "")}&status=${status}${season === undefined ? "" : `&season=${season ?? "none"}`}`)}
            selected={selection} onSelection={managed ? setSelection : undefined} render={(item) => (
            <article className="download-row" key={item.id}>
              {managed && <CheckBox label="" ariaLabel={`选择 ${item.title}`} checked={selection.includes(item.id)} onChange={on => setSelection(on ? [...selection, item.id] : selection.filter(id => id !== item.id))} />}
              <div className="download-file-icon">
                <FileVideo size={23} />
              </div>
              <div className="download-main">
                <button className="text-button" onClick={() => detail(item)}>
                  <h3>{item.title || item.name}</h3>
                </button>
                <div className="download-meta">
                  <Badge state={item.state} />
                  <span>
                    {downloaders.find(
                      (d) => d.id === (managed ? item.downloader_id : scope),
                    )?.name || (["ffmpeg", "http"].includes(item.details?.engine) || item.details?.builtin || item.details?.resource_type === "hls"
                      ? "内置流媒体下载" : "未选择下载器")}
                  </span>
                  {item.eta > 0 && item.eta < 8640000 && (
                    <span>约 {Math.ceil(item.eta / 60)} 分钟</span>
                  )}
                  {item.state==="queued" && item.details?.retry_at && <span role="status">{item.details.phase} · {new Date(item.details.retry_at).toLocaleTimeString()} 自动恢复</span>}
                  {item.state === "downloading" && item.details?.retry_wait && (
                    <span role="status">{item.details.phase}</span>
                  )}
                </div>
                <div className="progress-track">
                  <i
                    style={{
                      width: `${Math.min(item.progress || 0, 1) * 100}%`,
                    }}
                  />
                </div>
                {item.error && <p className="form-error">{item.error}</p>}
              </div>
              <div className="download-numbers">
                <strong>
                  {(item.details?.builtin || ["http", "ffmpeg"].includes(item.details?.engine)) && !item.details?.total_bytes && item.progress < 1 ? (item.state === "queued" ? "排队中" : item.state === "failed" ? "失败" : item.state === "cancelled" ? "已取消" : item.details?.retry_wait ? "重连中" : item.details?.phase || "准备中") : <>{Math.round((item.progress || 0) * 100)}<small>%</small></>}
                </strong>
                {item.state==="downloading" && item.speed>0 && item.details?.received_bytes>0 && <span>{bytes(item.speed)}/s</span>}
                {item.details?.fragments_total>0 && <span>{item.details.fragments_done}/{item.details.fragments_total} 片</span>}
                <span>{item.details?.received_bytes ? `已下载 ${bytes(item.details.received_bytes)}` : `${bytes(item.speed || 0)}/s`}</span>
              </div>
              <div className="row-actions">
                {canAct(item, "pause") && (
                  <Button
                    variant="ghost"
                    size="icon"
                    aria-label="暂停下载"
                    disabled={busy}
                    onClick={() => action(item, "pause")}
                  >
                    <Pause size={17} />
                  </Button>
                )}
                {canAct(item, "resume") && (
                  <Button
                    variant="ghost"
                    size="icon"
                    aria-label="继续下载"
                    disabled={busy}
                    onClick={() => action(item, "resume")}
                  >
                    <Play size={17} />
                  </Button>
                )}
                {item.state === "failed" && managed && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => action(item, "retry")}
                  >
                    重试
                  </Button>
                )}
                {canEdit(item) && <Button variant="outline" size="sm" disabled={busy} onClick={() => editTask(item)}>修改设置</Button>}
                {item.state === "failed" && item.details?.builtin && <Button asChild variant="outline" size="sm"><Link to="/settings">检查下载配置</Link></Button>}
                {item.can_cleanup && managed && <Button size="sm" variant="outline" disabled={busy} onClick={() => cleanup(item)}>清理任务</Button>}
                {item.state === "awaiting_path" && <><Button asChild variant="outline" size="sm"><Link to="/settings">配置目录</Link></Button><Button size="sm" disabled={busy} onClick={() => run(() => post("/downloads/sync"), "已提交目录检查")}>重试归档</Button></>}
                {item.state.startsWith("awaiting") && item.state !== "awaiting_path" && (
                  <Button asChild variant="outline" size="sm">
                    <Link to="/organize">去整理</Link>
                  </Button>
                )}
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label="下载详情"
                  onClick={() => detail(item)}
                >
                  <ChevronRight size={18} />
                </Button>
              </div>
            </article>
          )} />
        </div>
      )}{" "}
      {add && <DownloadForm onClose={() => setAdd(false)} />}
      {editDownload && <DownloadForm initial={editDownload} onClose={() => setEditDownload(null)} />}
      <Dialog
        title="下载详情"
        open={!!selected}
        onClose={() => setSelected(null)}
        wide
      >
        {selectedTask && (
          <>
            <div className="section-title">
              <h3>{selectedTask.title || selectedTask.name}</h3>
              <Badge state={selectedTask.state} />
            </div>
            {managed && taskDetail.isLoading && <Loading />}
            {managed && taskDetail.error && <ErrorState error={taskDetail.error} retry={() => taskDetail.refetch()} />}
            {sourceInfo && <dl className="download-source">
              {!!sourceInfo.name && <div><dt>来源</dt><dd>{sourceInfo.name}</dd></div>}
              {!!sourceInfo.road && <div><dt>线路</dt><dd>{sourceInfo.road}{sourceInfo.episode ? ` · ${sourceInfo.episode}` : ""}</dd></div>}
              {[[sourceInfo.url, sourceInfo.is_page ? "播放页" : "下载地址"], [sourceInfo.work_url, "作品页"]].map(([url, label]) =>
                /^https?:\/\//i.test(url || "") && <div key={label}><dt>{label}</dt><dd><a href={url} target="_blank" rel="noopener noreferrer">{url}</a></dd></div>)}
            </dl>}
            {remoteFiles.length > 0 && selectedTask.progress < 1 && <p className="muted">暂停后可调整下载文件</p>}
            {remoteFiles.length > 0 && (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>下载</th>
                      <th>文件</th>
                      <th>大小</th>
                      <th>进度</th>
                    </tr>
                  </thead>
                  <tbody>
                    {remoteFiles.map((f) => (
                      <tr key={f.index}>
                        <td>
                          <input
                            type="checkbox"
                            disabled={!canSelect(selectedTask)}
                            aria-label={`下载 ${f.name}`}
                            checked={selectedFiles.includes(f.index)}
                            onChange={(e) =>
                              setSelectedFiles(
                                e.target.checked
                                  ? [...selectedFiles, f.index]
                                  : selectedFiles.filter(
                                      (id) => id !== f.index,
                                    ),
                              )
                            }
                          />
                        </td>
                        <td className="path-cell">{f.name}</td>
                        <td>{bytes(f.size)}</td>
                        <td>{Math.round(f.progress * 100)}%</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {selectedTask.error && (
              <div className="form-error">{selectedTask.error}</div>
            )}
            <div className="dialog-footer">
              {managed && selectedTask.state === "failed" && <Button variant="outline" disabled={busy} onClick={() => action(selectedTask, "retry")}>重试</Button>}
              {canEdit(selectedTask) && <Button variant="outline" disabled={busy} onClick={() => editTask(selectedTask)}>修改设置</Button>}
              {canAct(selectedTask, "pause") && <Button variant="outline" disabled={busy} onClick={() => action(selectedTask, "pause")}>暂停</Button>}
              {canAct(selectedTask, "resume") && <Button variant="outline" disabled={busy} onClick={() => action(selectedTask, "resume")}>继续</Button>}
              {selectedTask.can_cleanup ? <Button disabled={busy} onClick={() => cleanup(selectedTask)}>清理任务</Button> : canAct(selectedTask, "cancel") && <Button
                disabled={busy}
                variant="destructive"
                onClick={async () => {
                  await action(selectedTask, "cancel");
                  setSelected(null);
                }}
              >
                移除任务并保留文件
              </Button>}
              {!managed && (
                <Button
                  variant="outline"
                  onClick={() => {
                    setAdopt(selectedTask);
                    setSelected(null);
                  }}
                >
                  接管并手动整理
                </Button>
              )}
              {remoteFiles.length > 0 && selectedTask.progress < 1 && (
                <Button
                  disabled={busy || !selectedFiles.length || !canSelect(selectedTask)}
                  onClick={() =>
                    run(
                      () =>
                        post(
                          `/downloaders/${managed ? selectedTask.downloader_id : scope}/tasks/${managed ? selectedTask.remote_id : selectedTask.id}/select`,
                          { indices: selectedFiles },
                        ),
                      "文件选择已保存",
                    )
                  }
                >
                  应用下载文件选择
                </Button>
              )}
            </div>
          </>
        )}
      </Dialog>
      <Dialog
        title="接管下载任务"
        description=""
        open={!!adopt}
        onClose={() => setAdopt(null)}
      >
        <Field label="目标媒体库">
          <select value={library} onChange={(e) => setLibrary(e.target.value)}>
            <option value="">请选择</option>
            {libraries.map((l) => (
              <option key={l.id} value={l.id}>
                {l.name}
              </option>
            ))}
          </select>
        </Field>
        <div className="dialog-footer">
          <Button
            disabled={!library || busy}
            onClick={async () => {
              const result = await run(
                () =>
                  post("/downloads/adopt", {
                    downloader_id: scope,
                    remote_id: adopt?.id,
                    library_id: library,
                  }),
                "已接管任务",
              );
              if (result) {
                setAdopt(null);
                setScope("managed");
              }
            }}
          >
            确认接管
          </Button>
        </div>
      </Dialog>
    </>
  );
}
