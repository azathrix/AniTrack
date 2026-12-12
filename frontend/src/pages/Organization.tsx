import { useSearchParams } from "react-router-dom";
import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Check } from "lucide-react";
import { api, post, pageItems, workPagination, type WorkPage, type Row } from "../api";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { Badge, CheckBox, Empty, ErrorState, Field, Loading, PageHead, useAction } from "../components/shared";
import { MatchDialog } from "../components/dialogs";
import { OrganizationGroups } from "../components/organization-groups";

export function WorkOrganization({ work, onClose }: { work: Row; onClose: () => void }) {
  const [selection, setSelection] = useState<string[]>([]);
  const [library, setLibrary] = useState(work.library_id || "");
  const [plan, setPlan] = useState<Row | null>(null);
  const { run, busy } = useAction();
  const { data: libraries = [] } = useQuery({ queryKey: ["libraries"], queryFn: ({ signal }) => api<Row[]>("/libraries", { signal }) });
  if (plan) return <OrganizationPreview plan={plan} onClose={onClose} onBack={() => setPlan(null)} />;
  return <Dialog title="整理" open onClose={onClose} wide>
    <Field label="媒体库"><select value={library} onChange={e => setLibrary(e.target.value)}><option value="">选择媒体库</option>{libraries.filter(l => l.kind === work.kind).map(l => <option key={l.id} value={l.id}>{l.name}</option>)}</select></Field>
    <OrganizationGroups files={work.files.map((f: Row) => ({ ...f, work_title: work.title, work_poster: work.poster, work_id: work.id, kind: work.kind }))} selection={selection} onSelect={setSelection} />
    <div className="dialog-footer organization-preview-footer"><span>已选 {selection.length} 个文件</span><Button disabled={busy || !selection.length || !library} onClick={async () => { const result = await run(() => post("/organization/preview", { file_ids: selection, library_id: library }), ""); if (result) setPlan(result); }}>预览</Button></div>
  </Dialog>;
}

export function OrganizationPreview({
  plan: initialPlan,
  onClose,
  onSubmitted,
  onBack,
}: {
  plan: Row;
  onClose: () => void;
  onSubmitted?: () => void;
  onBack?: () => void;
}) {
  const [plan, setPlan] = useState(initialPlan),
    [page, setPage] = useState(1),
    [conflictsOnly, setConflictsOnly] = useState(false),
    [templates, setTemplates] = useState<Row | null>(null),
    [recalculating, setRecalculating] = useState(false),
    [previewError, setPreviewError] = useState("");
  const { data: config } = useQuery({
    queryKey: ["settings"],
    queryFn: ({ signal }) => api<Row>("/settings", { signal }),
  });
  useEffect(() => {
    if (!templates) return;
    let active = true;
    setRecalculating(true);
    const timeout = setTimeout(() => {
      post<Row>("/organization/preview", {
        file_ids: initialPlan.entries.map((e: Row) => e.file_id),
        library_id: initialPlan.entries[0]?.library_id,
        templates,
      })
        .then((result) => {
          if (active) {
            setPlan(result);
            setPreviewError("");
          }
        })
        .catch((error) => {
          if (active) setPreviewError(error.message);
        })
        .finally(() => {
          if (active) setRecalculating(false);
        });
    }, 400);
    return () => {
      active = false;
      clearTimeout(timeout);
    };
  }, [templates, initialPlan]);
  const { run, busy } = useAction(),
    hasConflicts = plan.entries.some((e: Row) => e.status === "conflict"),
    completed = plan.state === "completed";
  const entries = plan.entries.filter((e: Row) => !conflictsOnly || e.status === "conflict");
  const pageCount = Math.max(1, Math.ceil(entries.length / 10));
  const currentPage = Math.min(page, pageCount);
  return (
    <Dialog
      title={completed ? "整理已完成" : "确认整理"}
      description={
        completed
          ? undefined
          : "确认后移动文件并写入元数据。"
      }
      open
      onClose={onClose}
      wide
    >
      <div className="preview-summary">
        <Badge>{plan.entries.length} 个媒体文件</Badge>
        <Badge>
          {plan.entries.reduce(
            (n: number, e: Row) => n + (e.operations?.length || 0),
            0,
          )}{" "}
          项文件操作
        </Badge>
        {hasConflicts && <Badge state="conflict">请先修正冲突</Badge>}
        {hasConflicts && <CheckBox label="只看冲突" checked={conflictsOnly} onChange={(value) => { setConflictsOnly(value); setPage(1); }} />}
        {!completed && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() =>
              setTemplates(
                templates || {
                  folder: config?.naming?.folder || "{title}{year}{id}",
                  tv:
                    config?.naming?.tv ||
                    "{title} - S{season:02d}E{episode:02d}",
                  movie: config?.naming?.movie || "{title}{year}",
                },
              )
            }
          >
            调整本次命名
          </Button>
        )}
      </div>
      {templates && (
        <div className="form-grid">
          {[
            ["folder", "目录模板"],
            ["tv", "剧集文件模板"],
            ["movie", "电影文件模板"],
          ].map(([key, label]) => (
            <Field label={label} key={key}>
              <input
                value={templates[key]}
                onChange={(e) =>
                  setTemplates({ ...templates, [key]: e.target.value })
                }
              />
            </Field>
          ))}
          <small className="muted">仅影响本次整理，路径会自动重新计算。</small>
        </div>
      )}
      {recalculating && <p role="status">正在更新预览…</p>}
      {previewError && (
        <p role="alert" className="form-error">
          {previewError}
        </p>
      )}
      <div className="preview-list organization-preview-list">
        {entries.slice((currentPage - 1) * 10, currentPage * 10).map((e: Row) => (
          <div
            key={e.file_id}
            className={`preview-entry ${e.status === "conflict" ? "has-error" : ""}`}
          >
            <div className="section-title">
              <strong>{e.title}</strong>
              <Badge state={e.status} />
            </div>
            <div className="path-change">
              <span>原位置</span>
              <code>{e.source}</code>
              <ArrowRight size={16} />
              <span>归档到</span>
              <code>{e.target || "等待匹配"}</code>
            </div>
            {e.error && <p className="form-error">{e.error}</p>}
            {e.operations?.slice(1).map((operation: Row) => (
              <div className="path-change" key={operation.source}>
                <span>关联字幕</span>
                <code>{operation.source}</code>
                <ArrowRight size={16} />
                <span>归档到</span>
                <code>{operation.target}</code>
              </div>
            ))}
            {e.metadata?.length > 0 && (
              <small>
                同步写入：
                {e.metadata
                  .map((p: string) => p.split(/[\\/]/).pop())
                  .join("、")}{" "}
                · 海报与背景图
              </small>
            )}
          </div>
        ))}
      </div>
      <div className="dialog-footer organization-preview-footer">
        {pageCount > 1 && <nav className="organization-pagination" aria-label="整理预览分页">
          <Button size="sm" variant="ghost" disabled={currentPage === 1} onClick={() => setPage(currentPage - 1)}>上一页</Button>
          <span>{currentPage} / {pageCount}</span>
          <Button size="sm" variant="ghost" disabled={currentPage === pageCount} onClick={() => setPage(currentPage + 1)}>下一页</Button>
        </nav>}
        <Button variant="outline" onClick={onBack || onClose}>
          {completed ? "关闭记录" : "返回修改"}
        </Button>
        {!completed && (
          <Button
            disabled={
              busy ||
              recalculating ||
              !!previewError ||
              hasConflicts ||
              !plan.entries.length
            }
            onClick={async () => {
              const result = await run(
                () => post(`/organization/${plan.id}/execute`),
                "已提交整理",
              );
              if (result) {
                onSubmitted?.();
                onClose();
              }
            }}
          >
            <Check size={16} />
            确认
          </Button>
        )}
      </div>
    </Dialog>
  );
}

export function OrganizePage() {
  const [params,setParams]=useSearchParams();
  const fileId=params.get("file")||"";
  const [page, setPage] = useState(1);
  const selectionRows = useRef(new Map<string, Row>());
  const [status, setStatus] = useState("pending"),
    [selection, setSelection] = useState<string[]>([]),
    [matching, setMatching] = useState(false),
    [plan, setPlan] = useState<Row | null>(null),
    [target, setTarget] = useState(""),
    { run, busy } = useAction();
  const history = status === "organized";
  const query = useQuery({
      queryKey: ["files", "review", status, page, fileId],
      queryFn: ({ signal }) => api<WorkPage | Row[]>(`/files?review=true&status=${status}&page=${page}${fileId?"&file_id="+encodeURIComponent(fileId):""}`, { signal }),
      refetchInterval: query => pageItems(query.state.data).some(item => ["queued", "running"].includes(item.attention_state)) ? 3000 : 30000,
      enabled: !history,
    }),
    records = useQuery({
      queryKey: ["organization", "history", page],
      queryFn: ({ signal }) => api<WorkPage | Row[]>(`/organization/history?page=${page}`, { signal }),
      refetchInterval: 30000,
      enabled: history,
    }),
    { data: libraries = [] } = useQuery({
      queryKey: ["libraries"],
      queryFn: ({ signal }) => api<Row[]>("/libraries", { signal }),
    });
  const currentQuery = history ? records : query;
  const files = [...pageItems(currentQuery.data)].sort(
      (a, b) =>
        (a.work_id || a.id).localeCompare(b.work_id || b.id) ||
        a.path.localeCompare(b.path),
    ),
    selectable = files.filter((f) => !["queued", "running"].includes(f.organization_job?.state) && !["queued", "running"].includes(f.attention_state));
  files.forEach(file => selectionRows.current.set(file.id, file));
  for (const id of selectionRows.current.keys()) if (!selection.includes(id) && !files.some(file => file.id === id)) selectionRows.current.delete(id);
  const selected = selection.map(id => selectionRows.current.get(id)).filter((file): file is Row => !!file);
  useEffect(() => {
    const currentFiles = pageItems(currentQuery.data);
    if (currentFiles)
      setSelection((current) => {
        const visible = current.filter((id) =>
          !currentFiles.some((file) => file.id === id && (["queued", "running"].includes(file.organization_job?.state)
            || ["queued", "running"].includes(file.attention_state))),
        );
        return visible.length === current.length ? current : visible;
      });
  }, [currentQuery.data]);
  async function cleanup(ids?: string[]) {
    const result = await run(async () => {
      const selectedIds = ids || (await api<Row[]>("/organization/history")).map(item => item.id);
      return selectedIds.length ? post("/organization/history/cleanup", { ids: selectedIds }) : { cleared: 0 };
    }, "已清除记录");
    if (result) setSelection(current => ids ? current.filter(id => !ids.includes(id)) : []);
  }
  async function preview() {
    const result = await run(
      () =>
        post("/organization/preview", {
          file_ids: selection,
          library_id: target || undefined,
        }),
      "",
    );
    if (result) setPlan(result);
  }
  return (
    <>
      <PageHead
        title="整理"
        description=""
        actions={
          history && files.length > 0 ? <Button variant="outline" disabled={busy} onClick={() => cleanup()}>清除全部</Button> : undefined
        }
      />
          {fileId && <Button variant="ghost" onClick={()=>setParams({})}>查看全部整理任务</Button>}
          <div className="section-toolbar">
            <div className="tabs">
              {[
                ["pending", "待处理"],
                ["unmatched", "待匹配"],
                ["unmapped", "待确认集数"],
                ["matched", "待整理"],
                ["conflict", "冲突"],
                ["failed", "失败"],
                ["missing", "文件缺失"],
                ["organized", "已整理"],
              ].map(([key, label]) => (
                <button
                  className={status === key ? "active" : ""}
                  key={key}
                  onClick={() => {
                    setStatus(key);
                    setPage(1);
                    setSelection([]);
                  }}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
          {currentQuery.isLoading ? (
            <Loading />
          ) : currentQuery.error ? (
            <ErrorState error={currentQuery.error} retry={() => currentQuery.refetch()} />
          ) : !files.length ? (
            <Empty title={history ? "暂无整理记录" : "暂无待处理文件"} description="" />
          ) : (
            <>
              <div className="selection-bar organization-selection">
                <CheckBox
                  checked={!!selectable.length && selectable.every(f => selection.includes(f.id))}
                  indeterminate={
                    selectable.some(f => selection.includes(f.id)) && !selectable.every(f => selection.includes(f.id))
                  }
                  onChange={(v) =>
                    setSelection(current => v ? [...new Set([...current, ...selectable.map(f => f.id)])] : current.filter(id => !selectable.some(f => f.id === id)))
                  }
                  label={`已选择 ${selection.length} ${history ? "条记录" : "个文件"}`}
                />
                <div className="toolbar-actions">
                  {history ? <Button size="sm" variant="outline" disabled={!selection.length || busy} onClick={() => cleanup(selection)}>清除所选</Button> : <>
                  <select
                    aria-label="整理目标媒体库"
                    value={target}
                    onChange={(e) => setTarget(e.target.value)}
                  >
                    <option value="">使用作品的媒体库</option>
                    {libraries.map((l) => (
                      <option value={l.id} key={l.id}>
                        {l.name}
                      </option>
                    ))}
                  </select>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={
                      !selection.length ||
                      new Set(selected.map((file) => file.work_id || file.id))
                        .size > 1
                    }
                    title="匹配时请一次选择一部作品，可使用作品或季的全选框"
                    onClick={() => setMatching(true)}
                  >
                    匹配
                  </Button>
                  <Button
                    size="sm"
                    disabled={!selection.length || busy}
                    onClick={preview}
                  >
                    预览整理
                    <ArrowRight size={15} />
                  </Button>
                  </>}
                </div>
              </div>
              <OrganizationGroups
                pagination={workPagination(currentQuery.data, setPage)}
                key={status}
                files={files}
                selection={selection}
                onSelect={setSelection}
                history={history}
                busy={busy}
                onCleanup={history ? cleanup : undefined}
                onRetry={history ? undefined : (jobId) => run(() => post(`/jobs/${jobId}/retry`), "已提交重试")}
                onMatch={history ? undefined : (ids) => {
                  setSelection(ids);
                  setMatching(true);
                }}
              />
            </>
          )}
      {matching && (
        <MatchDialog files={selected} onClose={() => setMatching(false)} />
      )}{" "}
      {plan && (
        <OrganizationPreview
          plan={plan}
          onClose={() => setPlan(null)}
          onSubmitted={() => setSelection([])}
        />
      )}
    </>
  );
}
