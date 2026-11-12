import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, post, put, type Row } from "../api";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";
import { Badge, CheckBox, Empty, ErrorState, Field, Loading, Poster, useAction } from "./shared";
import { DownloadForm } from "./dialogs";
import { bytes } from "../lib/utils";
import { SourceSearch } from "./source-search";
import { Pagination } from "./pagination";
import { EpisodeOffset } from "./episode-offset";
import { sameWebsite, sourceKey, websiteSourceLabel, websiteSources } from "../lib/website-sources";
import { useCompletionDraft } from "../lib/completion-draft";

function episodeChoiceKey(entry: Row): string {
  return JSON.stringify([entry.source_id || entry.url, entry.source_episode, entry.title]);
}

export function ResourceBrowser({ work, onClose, onSubmitted, inline = false, mode = "completion", initialSource, requestedEpisode }: {
  work?: Row; onClose?: () => void; onSubmitted?: () => void; inline?: boolean; mode?: "completion" | "follow"; initialSource?: Row;
  requestedEpisode?: { season: number; number: number };
}) {
  const [q, setQ] = useState(work?.title || ""), [searchId, setSearchId] = useState(""),
    [picked, setPicked] = useState<Row | null>(null), [roads, setRoads] = useState<Row[]>([]),
    [road, setRoad] = useState(0), [target, setTarget] = useState<Row | null>(work || null),
    [library, setLibrary] = useState(work?.library_id || ""), [season, setSeason] = useState(String(work?.metadata_source?.season ?? 1)),
    [preview, setPreview] = useState<Row | null>(null), [selected, setSelected] = useState<string[]>([]),
    [refresh, setRefresh] = useState(0), [previewError, setPreviewError] = useState(""),
    [metadataQ, setMetadataQ] = useState(""), [metadataProvider, setMetadataProvider] = useState("bangumi"), [candidates, setCandidates] = useState<Row[]>([]),
    [download, setDownload] = useState<Row | null>(null), [followed, setFollowed] = useState(false),
    [quality, setQuality] = useState<Record<string, Row>>({}),
    { run, busy } = useAction();
  const [episodePage, setEpisodePage] = useState(1);
  const [mappingPending, setMappingPending] = useState(false);
  const [adjusting, setAdjusting] = useState(!initialSource || !work?.confirmed || !(initialSource.library_id || work.library_id));
  const [entryFilter, setEntryFilter] = useState("missing"), [editingEntries, setEditingEntries] = useState(false);
  const [roadsLoading, setRoadsLoading] = useState(false), [roadsError, setRoadsError] = useState("");
  const sourceRequest = useRef(0);
  const sourceAbort = useRef<AbortController | null>(null);
  const selection = useRef<{ scope: string; keys: Set<string> } | null>(null);
  const targetDetail = useQuery({ queryKey: ["work", target?.id],
    queryFn: ({ signal }) => api<Row>(`/works/${target!.id}?compact=true`, { signal }), enabled: !!target?.id && target.id !== work?.id });
  const targetInfo = target?.id === work?.id ? work : targetDetail.data;
  const savedSources = websiteSources(targetInfo).filter(item => item.season === Number(season));
  const pickedSource = picked && { ...picked, rule_id: picked.group.rule_id };
  const savedBinding = savedSources.find(item => sameWebsite(item, pickedSource));
  const original = savedBinding || (picked?.work_id === target?.id && picked?.season === Number(season) ? picked : null);
  const draft = useCompletionDraft(pickedSource ? JSON.stringify([target?.id || "", Number(season), sourceKey(pickedSource)]) : "", {
    episode_offset: original?.episode_offset ?? 0, mappings: original?.mappings || {}, label: original?.label ?? picked?.title?.slice(0, 100) ?? "",
  });
  const offset = String(draft.value.episode_offset), mappings = draft.value.mappings, label = draft.value.label;
  const movie = target?.kind === "movie";
  const { data: libraries = [] } = useQuery({ queryKey: ["libraries"], queryFn: ({ signal }) => api<Row[]>("/libraries", { signal }) });
  const { data: works = [] } = useQuery({ queryKey: ["works", "binding"], queryFn: ({ signal }) => api<Row[]>("/works", { signal }) });
  const { data: defaults } = useQuery({ queryKey: ["subscription-defaults"], queryFn: ({ signal }) => api<Row>("/subscriptions/defaults", { signal }) });
  const search = useQuery({ queryKey: ["resource-search", searchId], queryFn: ({ signal }) => api<Row>(`/resources/search/${searchId}`, { signal }),
    enabled: !!searchId, refetchInterval: (query) => ["queued", "running"].includes(query.state.data?.state) ? 1000 : false });
  const groups: Row[] = search.data?.result?.groups || [];
  function submitted() {
    setDownload(null); setPicked(null); setPreview(null); setSelected([]);
    (onSubmitted || onClose)?.();
  }
  async function find(e: FormEvent) {
    e.preventDefault();
    const result = await run(() => post("/resources/search", { q }), "", []);
    if (result) setSearchId(result.id);
  }
  async function loadRoads(group: Row, item: Row) {
    const request = ++sourceRequest.current;
    sourceAbort.current?.abort();
    const controller = new AbortController();
    sourceAbort.current = controller;
    setRoadsLoading(true); setRoadsError("");
    try {
      const result = await api<Row[]>(`/rules/${group.rule_id}/chapters?source=${encodeURIComponent(item.source)}`, { signal: controller.signal });
      if (request === sourceRequest.current) setRoads(result);
    } catch (error) {
      if (!controller.signal.aborted && request === sourceRequest.current) setRoadsError((error as Error).message);
    } finally {
      if (request === sourceRequest.current) setRoadsLoading(false);
    }
  }
  function choose(group: Row, item: Row) {
    sourceRequest.current++; sourceAbort.current?.abort(); setRoadsLoading(false); setRoadsError("");
    const saved = savedSources.find(binding => sameWebsite(binding, { ...item, rule_id: group.rule_id }));
    item = { ...saved, ...item };
    setAdjusting(!target?.confirmed || !item.work_id || !(item.library_id || library));
    setPicked({ ...item, group }); setRoads([]); setRoad(item.road || 0); setPreview(null); setFollowed(false); setEditingEntries(false);
    if (item.library_id) setLibrary(item.library_id);
    setMetadataQ(item.title || target?.title || ""); setCandidates([]);
    if (group.kind !== "rss") void loadRoads(group, item);
  }
  useEffect(() => {
    if (initialSource) void choose({ rule_id: initialSource.rule_id, name: initialSource.rule_name || "", kind: "website" }, initialSource);
    return () => { sourceRequest.current++; sourceAbort.current?.abort(); };
  }, []);
  const input = () => ({ work_id: target?.id, library_id: library, season: Number(season),
    rule_id: picked?.group.rule_id, source: picked?.source, road, road_name: roads[road]?.name,
    episode_offset: Number(offset), mappings, label });
  const ready = !!(target?.confirmed && targetInfo && library && season !== "" && roads[road]);
  // Notes do not change episode availability or invalidate a user's selection.
  const inputKey = JSON.stringify({ ...input(), label: undefined });
  const selectionScope = JSON.stringify([target?.id, season, picked?.group.rule_id, picked?.source, road]);
  const canPreview = ready && picked?.group.kind !== "rss";
  const currentPreview = preview?._input === inputKey ? preview : null;
  const filterEntries = (entries: Row[]) => mode === "completion" && !movie && entryFilter === "missing" ? entries.filter(entry => entry.state === "missing") : entries;
  const visibleEntries = filterEntries(currentPreview?.entries || []);
  const currentEpisodePage = Math.min(episodePage, Math.max(1, Math.ceil(visibleEntries.length / 20)));
  const availableIds: string[] = currentPreview?.entries.filter((entry: Row) => entry.state === "missing").map((entry: Row) => entry.id) || [];
  const allSelected = availableIds.length > 0 && selected.length === availableIds.length;
  function selectEntries(ids: string[], entries: Row[] = currentPreview?.entries || []) {
    const selectedIds = new Set(ids);
    selection.current = { scope: selectionScope, keys: new Set(entries.filter(entry => selectedIds.has(entry.id)).map(episodeChoiceKey)) };
    setSelected(ids);
  }
  const currentSubscription = targetInfo?.subscriptions?.find((item: Row) => item.enabled && item.work_id === target?.id
    && item.season === Number(season) && sameWebsite(item.binding, input()));
  const unchangedSubscription = currentSubscription && currentSubscription.library_id === library
    && (currentSubscription.binding.road || 0) === road && (currentSubscription.binding.episode_offset || 0) === Number(offset)
    && (currentSubscription.binding.label || "") === label && JSON.stringify(currentSubscription.binding.mappings || {}) === JSON.stringify(mappings);
  async function inspect(entry: Row) {
    if (!currentPreview) return;
    const id = `${currentPreview.preview_id}:${entry.id}`;
    setQuality(values => ({ ...values, [id]: { loading: true } }));
    try {
      const result = await post<Row>("/completion/quality", { preview_id: currentPreview.preview_id, entry_id: entry.id });
      setQuality(values => ({ ...values, [id]: result }));
    } catch {
      setQuality(values => ({ ...values, [id]: { warning: "暂时无法检测，可重试" } }));
    }
  }
  useEffect(() => {
    const controller = new AbortController();
    setPreview(null); setSelected([]); setPreviewError(""); setFollowed(false);
    if (selection.current?.scope !== selectionScope) setEpisodePage(1);
    if (!canPreview) return;
    const timer = setTimeout(() => {
      api<Row>("/completion/preview", { method: "POST", body: inputKey, signal: controller.signal }).then((result) => {
        if (controller.signal.aborted) return;
        setPreview({ ...result, _input: inputKey });
        const available = result.entries.filter((entry: Row) => entry.state === "missing").map((entry: Row) => entry.id);
        const requested = initialSource?.requested_episode_id;
        const sameLine = picked?.source === initialSource?.source && road === (initialSource?.road || 0);
        const previous = selection.current;
        let chosen = requested && sameLine ? result.entries.filter((entry: Row) => entry.state === "missing" && (entry.source_id === requested || entry.url === requested)).map((entry: Row) => entry.id) : movie ? available.slice(0, 1) : available;
        if (requestedEpisode && target?.id === work?.id) {
          const matches = result.entries.filter((entry: Row) => entry.state === "missing" && entry.season === requestedEpisode.season && entry.episode === requestedEpisode.number);
          chosen = matches.length === 1 ? [matches[0].id] : [];
        }
        if (previous?.scope === selectionScope) {
          chosen = result.entries.filter((entry: Row) => entry.state === "missing" && previous.keys.has(episodeChoiceKey(entry))).map((entry: Row) => entry.id);
        }
        selectEntries(chosen, result.entries);
        const entries = filterEntries(result.entries);
        const requestedIndex = entries.findIndex(entry => chosen.includes(entry.id));
        setEpisodePage(page => requestedEpisode && previous?.scope !== selectionScope && requestedIndex >= 0
          ? Math.floor(requestedIndex / 20) + 1 : Math.min(page, Math.max(1, Math.ceil(entries.length / 20))));
      }).catch((error) => { if (!controller.signal.aborted) setPreviewError(error.message); });
    }, 250);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [inputKey, selectionScope, canPreview, refresh, movie]);
  async function follow() {
    const { work_id, library_id, season, ...binding } = input();
    const existing = targetInfo?.subscriptions?.find((s: Row) => s.enabled && s.work_id === work_id && s.season === season && sameWebsite(s.binding, binding));
    const result = await run(() => (existing ? put(`/subscriptions/${existing.id}`, { ...existing, work_id, season, binding: { ...existing.binding, ...binding }, library_id }) : post("/subscriptions", { kind: "kazumi", work_id, library_id, season, binding,
      schedule_kind: "daily", timezone: defaults?.timezone || "Asia/Hong_Kong" })), "已追番");
    if (result) { draft.markSaved(); setFollowed(true); if (mode === "follow") submitted(); }
  }
  async function bindWork(candidate: Row) {
    const result = await run(() => post("/metadata/import", { provider: candidate.provider || metadataProvider, external_id: candidate.external_id,
      kind: target?.kind || "tv", season: Number(season), library_id: library || undefined }), "已匹配");
    if (result) { setTarget(result); setPreview(null); }
  }
  const bindingUI = <section className="source-binding">
    <div className="form-grid">
      <Field label="关联作品"><select value={target?.id || ""} onChange={(e) => {
        const selected = works.find((w) => w.id === e.target.value) || null;
        setTarget(selected); setPreview(null); setFollowed(false);
        setLibrary(selected?.library_id || "");
      }}><option value="">新作品 · 在下方匹配</option>{works.map((w) => <option key={w.id} value={w.id}>{w.title}{w.year ? ` (${w.year})` : ""}</option>)}</select></Field>
      <Field label="归档媒体库"><select value={library} onChange={(e) => { setLibrary(e.target.value); setPreview(null); }}>
        <option value="">请选择</option>{libraries.filter((l) => l.kind === (target?.kind || "tv")).map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}</select></Field>
      {!movie && <Field label="目标季"><input type="number" min="0" value={season} onChange={(e) => { setSeason(e.target.value); setPreview(null); }} /></Field>}
      {!movie && picked?.group.kind !== "rss" && <EpisodeOffset value={offset} onPendingChange={setMappingPending} onChange={value => { draft.update({ episode_offset: Number(value) }); setPreview(null); }} />}
      {picked?.group.kind !== "rss" && <Field label="来源备注"><input maxLength={100} placeholder="例如：上半部、下半部" value={label} onChange={e => { draft.update({ label: e.target.value }); setFollowed(false); }} /></Field>}
    </div>
    {targetDetail.error && target?.id !== work?.id && <ErrorState error={targetDetail.error} retry={() => targetDetail.refetch()} />}
    {!target?.confirmed && <>
      <form className="search-toolbar" onSubmit={async (e) => { e.preventDefault();
        const result = await run(() => api<Row[]>(`/metadata/search?provider=${metadataProvider}&kind=${target?.kind || "tv"}&q=${encodeURIComponent(metadataQ)}`), "", []);
        if (result) setCandidates(result);
      }}><select aria-label="匹配来源" value={metadataProvider} onChange={e => {setMetadataProvider(e.target.value);setCandidates([]);}}><option value="bangumi">Bangumi</option><option value="tmdb">TMDB</option></select><input aria-label="匹配作品名称" placeholder="作品名" value={metadataQ} onChange={(e) => setMetadataQ(e.target.value)} /><Button disabled={busy}>搜索</Button></form>
      <div className="source-card-grid">{candidates.map((c) => <button className="source-card" key={c.external_id} disabled={busy} onClick={() => bindWork(c)}>
        <Poster url={c.poster} title={c.title} /><strong>{c.title} {c.year ? `(${c.year})` : ""}</strong></button>)}</div>
    </>}
  </section>;
  const footer = picked && picked.group.kind !== "rss" ? <div className="dialog-footer source-import-footer">
            {!currentSubscription && <Button variant="outline" disabled={busy || mappingPending || !currentPreview} onClick={async () => { if (await run(() => put(`/works/${target!.id}/website-sources`, input()), "来源已保存")) draft.markSaved(); }}>保存来源</Button>}
            {!movie && !targetInfo?.airing?.[String(season)]?.ended && <Button variant="outline" disabled={busy || mappingPending || !currentPreview || followed || unchangedSubscription} onClick={follow}>{followed || unchangedSubscription ? "已追番" : currentSubscription ? "保存追番设置" : "追番"}</Button>}
            {mode === "completion" && <Button disabled={busy || mappingPending || !currentPreview || !selected.length} onClick={async () => {
              const result = await run(() => post("/completion/submit", { preview_id: currentPreview!.preview_id, selected_ids: selected, label }), "已加入下载");
              if (result) { draft.markSaved(); submitted(); }
            }}>下载所选 {currentPreview ? selected.length : 0} {movie ? "项" : "集"}</Button>}
          </div> : null;
  const content = <>
    {!!savedSources.length && <Field label="已录入来源"><select value={savedSources.findIndex(item => sameWebsite(item, { ...picked, rule_id: picked?.group.rule_id }))} onChange={e => {
      const item = savedSources[Number(e.target.value)];
      if (item) void choose({ rule_id: item.rule_id, name: item.rule_name || "", kind: "website" }, item);
    }}><option value={-1} disabled>请选择</option>{savedSources.map((item, index) => <option key={index} value={index}>{websiteSourceLabel(item)}</option>)}</select></Field>}
    {!picked && <>
    <form className="search-toolbar" onSubmit={find}><input aria-label="搜索资源" placeholder="作品名" required value={q} onChange={(e) => setQ(e.target.value)} />
      <Button disabled={busy}>搜索</Button></form>
    {search.isFetching && !groups.length && <Loading />}
    {search.error && <div className="form-error">{search.error.message}</div>}
    {groups.filter(group => mode !== "follow" || group.kind !== "rss").map((group) => <section className="source-section" key={group.id}>
      <div className="section-title"><h3>{group.name}</h3><span>{group.state === "queued" ? "搜索中…" : `${group.items.length} 个结果`}</span></div>
      {group.state === "failed" && <div className="source-error"><span>{group.error}</span><Button size="sm" variant="outline" disabled={busy || ["queued", "running"].includes(search.data?.state)} onClick={async () => {
        const result = await run(() => post(`/resources/search/${searchId}/retry`, { source_id: group.id }), "", []); if (result) search.refetch();
      }}>重试</Button></div>}
      <div className="source-card-grid">{group.items.map((item: Row, index: number) => <button className="source-card" key={item.id || `${item.source}-${index}`} onClick={() => choose(group, item)}>
        <Poster url={item.poster} title={item.title} /><strong>{item.title}</strong></button>)}</div>
      {group.state === "completed" && !group.items.length && <p className="muted">没有找到匹配结果</p>}
    </section>)}
    {!groups.length && !search.isFetching && <Empty title={searchId ? "暂无来源" : "搜索资源"}
      description={searchId ? "请在设置中添加来源。" : ""} icon="search" />}
    </>}
      {picked && <>
        <Button variant="ghost" onClick={() => { sourceRequest.current++; sourceAbort.current?.abort(); setRoadsLoading(false); setPicked(null); }}>{searchId ? "← 返回搜索结果" : "查找其他来源"}</Button>
        <p className="muted">{picked.group.name}</p>
        <div className="binding-summary" aria-label="当前补全目标"><div><strong>{target?.title || "请选择作品"}</strong>
          <span>{[movie ? "电影" : Number(season) === 0 ? "特别篇" : `第 ${season} 季`, libraries.find(item => item.id === library)?.name].filter(Boolean).join(" · ")}</span></div>
          <Button variant="outline" size="sm" disabled={mappingPending} aria-expanded={adjusting || !target?.confirmed || !library} onClick={() => setAdjusting(value => !value)}>{adjusting ? "收起设置" : "调整"}</Button>
        </div>
        {(adjusting || !target?.confirmed || !library) && bindingUI}
        {draft.dirty && <div className="draft-status" role="status"><span>修改已应用，未保存</span><Button size="sm" variant="ghost" disabled={busy} onClick={() => draft.reset()}>撤销修改</Button></div>}
        {picked.group.kind === "rss" ? <>
          <Button disabled={!target?.confirmed || !library} onClick={() => setDownload({ origin: "resource", uri: picked.uri, title: picked.title,
            work_id: target?.id, work_title: target?.title, work_kind: target?.kind, work_confirmed: target?.confirmed, library_id: library,
            season: picked.parsed?.season ?? Number(season), episode: picked.parsed?.episode ?? "", episode_end: picked.parsed?.episode_end ?? "" })}>下载此资源</Button>
        </> : <>
          {roadsLoading && <Loading text="正在获取线路…" />}
          {!!roads.length && <Field label="播放线路"><select value={road} onChange={(e) => { setRoad(Number(e.target.value)); setPreview(null); }}>
            {!roads[road] && <option value={road} disabled>原线路不存在，请重新选择</option>}
            {roads.map((r, i) => <option value={i} key={i}>{r.name} · {r.episodes.length} 条</option>)}</select></Field>}
          {!roadsLoading && !roads.length && <div className="form-error">{roadsError || "未取得可用线路"} <Button variant="outline" onClick={() => loadRoads(picked.group, picked)}>重试获取线路</Button></div>}
          {!ready && roads[road] && <details className="website-episode-list" open><summary>{movie ? "视频" : "剧集"} · {roads[road].episodes.length} 条</summary>
            <div className="episode-chips">{roads[road].episodes.slice((episodePage - 1) * 20, episodePage * 20).map((entry: Row, index: number) => <span key={index}>{entry.title}</span>)}</div>
            <Pagination page={episodePage} total={roads[road].episodes.length} onChange={setEpisodePage} />
          </details>}
          {canPreview && !currentPreview && !previewError && <Loading />}
          {previewError && <div className="form-error">{previewError} <Button variant="outline" onClick={() => setRefresh((value) => value + 1)}>重试加载剧集</Button></div>}
          {currentPreview && <section className="completion-preview">
            <div className="section-title"><h3>{mode === "follow" ? "剧集" : "选择下载"}</h3>{mode === "completion" && !movie && <CheckBox label="全选缺集" checked={allSelected} indeterminate={selected.length > 0 && !allSelected} disabled={!availableIds.length}
              onChange={() => selectEntries(allSelected ? [] : availableIds)} />}</div>
            {!movie && <div className="completion-tools">
              {mode === "completion" && <div className="tabs compact" aria-label="剧集范围">{[["missing", "仅缺集"], ["all", "全部"]].map(([value, name]) => <button key={value} aria-pressed={entryFilter === value} className={entryFilter === value ? "active" : ""} onClick={() => { setEntryFilter(value); setEpisodePage(1); }}>{name}</button>)}</div>}
              <Button variant="outline" size="sm" aria-pressed={editingEntries} onClick={() => { setEditingEntries(value => !value); if (!editingEntries) setEntryFilter("all"); }}>{editingEntries ? "完成编辑" : "编辑集号"}</Button>
            </div>}
            {requestedEpisode && !selected.length && <p className="muted">未选中第 {requestedEpisode.season} 季第 {requestedEpisode.number} 集，可核对映射或切换来源。</p>}
            {!visibleEntries.length && <p className="muted">{entryFilter === "missing" ? "本来源暂无可下载缺集" : "暂无剧集"}</p>}
            <div className="completion-entries paginated">{visibleEntries.slice((currentEpisodePage - 1) * 20, currentEpisodePage * 20).map((entry: Row) => <div className={`completion-entry${movie ? " movie-entry" : ""}${!editingEntries || movie ? " completion-entry-compact" : ""}${mode === "follow" ? " completion-entry-follow" : ""}`} key={entry.id}>
              {mode === "completion" && <input type="checkbox" aria-label={`下载 ${entry.title}`} disabled={entry.state !== "missing"} checked={selected.includes(entry.id)} onChange={(e) => selectEntries(e.target.checked ? movie ? [entry.id] : [...selected, entry.id] : selected.filter((id) => id !== entry.id))} />}
              <div><strong>{entry.title}</strong><small>{entry.reason || (movie ? "" : `第 ${entry.season} 季 · 第 ${entry.episode} 集`)}</small>
                {mode === "completion" && (() => {
                  const info = quality[`${currentPreview.preview_id}:${entry.id}`];
                  return <details className="entry-quality"><summary>画质 / 大小</summary><small className="source-quality">
                    {info && !info.loading && <span>{info.videos?.length ? info.videos.map((v: Row) => `${v.width}×${v.height}`).join(" / ") : "画质未知"} · {info.size ? bytes(info.size) : "大小未知"}</span>}
                    <button type="button" className="text-button" disabled={info?.loading} title={info?.warning || "读取媒体信息，不创建下载任务"} onClick={() => inspect(entry)}>{info?.loading ? "检测中…" : info?.warning ? "重试检测" : info ? "重新检测" : "检测"}</button>
                  </small></details>;
                })()}
              </div>
              <Badge state={entry.state}>{entry.state === "missing" ? "可下载" : entry.state === "unmapped" ? "待修正" : undefined}</Badge>
              {!movie && editingEntries && <input key={`${entry.id}:${entry.episode}`} aria-label={`目标集号 ${entry.title}`} data-escape-edit title="输入后按 Enter 或移开焦点应用" type="number" min="0" defaultValue={entry.episode ?? ""} onBlur={(e) => {
                if (!e.currentTarget.validity.valid || e.currentTarget.value === "") { e.currentTarget.value = String(entry.episode ?? ""); return; }
                const number = Number(e.currentTarget.value);
                if (number === entry.episode) return;
                const key = entry.source_episode == null ? `title:${entry.title}` : String(entry.source_episode);
                draft.update({ mappings: { ...mappings, [key]: number } });
              }} onKeyDown={e => {
                if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); e.currentTarget.value = String(entry.episode ?? ""); e.currentTarget.blur(); }
                if (e.key === "Enter") { e.preventDefault(); e.currentTarget.blur(); }
              }} />}
            </div>)}</div>
            <Pagination page={currentEpisodePage} total={visibleEntries.length} onChange={setEpisodePage} />
          </section>}

        </>}
      </>}
    {download && <DownloadForm initial={download} onClose={() => setDownload(null)} onSubmitted={submitted} />}
  </>;
  const description = [target?.title, !movie ? Number(season) === 0 ? "特别篇" : `第 ${season} 季` : ""].filter(Boolean).join(" · ");
  return inline ? <div className="resource-browser"><div className="resource-scroll">{content}</div>{footer}</div>
    : <Dialog title={mode === "follow" ? "追番" : "补全资源"} description={description} open onClose={onClose || (() => {})} wide panel footer={footer}>{content}</Dialog>;
}

export function WebsiteSubscriptionForm({ item, onClose }: { item: Row; onClose: () => void }) {
  const [searching, setSearching] = useState(false);
  const [form, setForm] = useState<Row>({ ...item, binding: { ...item.binding } }), { run, busy } = useAction();
  const { data: rules = [] } = useQuery({ queryKey: ["rules"], queryFn: ({ signal }) => api<Row[]>("/rules", { signal }) });
  const { data: libraries = [] } = useQuery({ queryKey: ["libraries"], queryFn: ({ signal }) => api<Row[]>("/libraries", { signal }) });
  const roads = useQuery({ queryKey: ["subscription-roads", form.binding.rule_id, form.binding.source],
    queryFn: ({ signal }) => api<Row[]>(`/rules/${form.binding.rule_id}/chapters?source=${encodeURIComponent(form.binding.source)}`, { signal }),
    enabled: !!form.binding.rule_id && !!form.binding.source && (form.binding.rule_id !== item.binding.rule_id || form.binding.source !== item.binding.source) });
  const sourceChanged = form.binding.rule_id !== item.binding.rule_id || form.binding.source !== item.binding.source;
  const bind = (key: string, value: any) => setForm({ ...form, binding: { ...form.binding, ...(["rule_id", "source"].includes(key) ? { road: 0 } : {}), [key]: value, road_name: "" } });
  if (searching) return <Dialog title="搜索" open onClose={() => setSearching(false)} wide><SourceSearch title={item.work?.title || ""} onSelect={source => {
    setForm({ ...form, binding: { rule_id: source.rule_id, source: source.source, road: 0, road_name: "", episode_offset: 0, mappings: {} } });
    setSearching(false);
  }} /></Dialog>;
  return <Dialog title="追番设置" description={item.work?.title} open onClose={onClose}>
    <form className="form-stack" onSubmit={async (e) => { e.preventDefault();
      const result = await run(() => put(`/subscriptions/${item.id}`, { ...form, downloader_id: null }), "已保存"); if (result) onClose();
    }}>
      <Field label="来源"><div className="toolbar-actions"><select value={form.binding.rule_id} onChange={(e) => bind("rule_id", e.target.value)}>{rules.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select><Button type="button" variant="outline" onClick={() => setSearching(true)}>搜索</Button></div></Field>
      <Field label="来源备注"><input maxLength={100} placeholder="例如：上半部、下半部" value={form.binding.label || ""} onChange={e => setForm({ ...form, binding: { ...form.binding, label: e.target.value } })} /></Field>
      <Field label="作品页面"><input required value={form.binding.source} onChange={(e) => bind("source", e.target.value)} /></Field>
      <Field label="线路"><div className="toolbar-actions"><select value={form.binding.road || 0} onChange={e => bind("road", Number(e.target.value))}>{roads.data ? roads.data.map((road, index) => <option key={index} value={index}>{road.name}</option>) : <option value={form.binding.road || 0}>{form.binding.road_name || `线路 ${Number(form.binding.road || 0) + 1}`}</option>}</select><Button type="button" variant="outline" disabled={roads.isFetching || !form.binding.source || !form.binding.rule_id} onClick={() => roads.refetch()}>获取线路</Button></div></Field>
      {roads.error && <p className="form-error">{roads.error.message}</p>}
      <Field label="目标季"><input type="number" min="0" value={form.season} onChange={(e) => setForm({ ...form, season: Number(e.target.value) })} /></Field>
      <Field label="归档媒体库"><select value={form.library_id} onChange={(e) => setForm({ ...form, library_id: e.target.value })}>{libraries.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}</select></Field>
      <Field label="检查时间"><select value={form.schedule_kind} onChange={(e) => setForm({ ...form, schedule_kind: e.target.value })}><option value="daily">每天 00:00</option><option value="interval">按间隔检查</option></select></Field>
      {form.schedule_kind === "interval" && <Field label="间隔（分钟）"><input type="number" min="5" value={form.interval_minutes} onChange={(e) => setForm({ ...form, interval_minutes: Number(e.target.value) })} /></Field>}
      <Field label="时区"><input required value={form.timezone} onChange={(e) => setForm({ ...form, timezone: e.target.value })} /></Field>
      <p className="muted">更换来源、线路或目标季会重置追踪起点。</p>
      <div className="dialog-footer"><Button type="button" variant="outline" onClick={onClose}>取消</Button><Button disabled={busy || roads.isFetching || (sourceChanged && !roads.data?.length)}>保存</Button></div>
    </form>
  </Dialog>;
}
