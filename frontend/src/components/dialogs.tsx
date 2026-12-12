import { useEffect, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  Check,
  Download,
  FileVideo,
  Search,
  SlidersHorizontal,
} from "lucide-react";
import { api, post, put, type Row } from "../api";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";
import { TorrentFiles } from "./torrent-files";
import { Pagination } from "./pagination";
import {
  Badge,
  CheckBox,
  Empty,
  ErrorState,
  Field,
  Loading,
  Poster,
  useAction,
} from "./shared";

export function DownloadForm({
  onClose,
  onSubmitted,
  initial = {},
}: {
  onClose: () => void;
  onSubmitted?: () => void;
  initial?: Row;
}) {
  const { data: downloaders = [] } = useQuery({
    queryKey: ["downloaders"],
    queryFn: ({ signal }) => api<Row[]>("/downloaders", { signal }),
  });
  const { data: libraries = [] } = useQuery({
    queryKey: ["libraries"],
    queryFn: ({ signal }) => api<Row[]>("/libraries", { signal }),
  });
  const [form, setForm] = useState<Row>({
      uri: "",
      title: "",
      downloader_id: "",
      library_id: "",
      season: 1,
      episode: "",
      resource_type: "auto",
      origin: "manual",
      episode_end: "",
      ...initial,
    }),
    [torrentPreview, setTorrentPreview] = useState<Row | null>(null),
    [torrentFiles, setTorrentFiles] = useState<number[]>([]),
    { run, busy } = useAction();
  const set = (k: string, v: any) => setForm({ ...form, [k]: v,
    ...(k === "uri" && /^(magnet|torrent):/i.test(v) ? { resource_type: "auto" } : {}) });
  const editing = !!initial.id;
  const remoteLocked = !!initial.remote_id;
  const isTorrent = form.uri.startsWith("torrent:");
  const needsDownloader = form.uri.startsWith("magnet:") || isTorrent ||
    (!form.builtin && form.resource_type !== "hls" && form.resource_type !== "page" && !/\.m3u8(?:[?#]|$)/i.test(form.uri));
  const numberOrEmpty = (value: any) =>
    value === "" || value == null ? undefined : Number(value);
  const autoArchive =
    form.origin !== "manual" && form.work_confirmed && form.library_id &&
    (form.work_kind === "movie" ||
      (numberOrEmpty(form.season) !== undefined && numberOrEmpty(form.episode) !== undefined &&
        (numberOrEmpty(form.episode_end) === undefined || Number(form.episode_end) === Number(form.episode))));
  async function submit(e: FormEvent) {
    e.preventDefault();
    const retry = editing && (e.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "retry";
    const result = await run(
      async () => {
        const body = {
          ...form,
          downloader_id: form.downloader_id || undefined,
          library_id: form.library_id || undefined,
          work_id: form.work_id || undefined,
          season: numberOrEmpty(form.season),
          episode: numberOrEmpty(form.episode),
          episode_end: numberOrEmpty(form.episode_end),
          ...(torrentPreview ? { preview_id: torrentPreview.preview_id, selected_ids: torrentFiles } : {}),
        };
        if (!editing && torrentPreview) return post("/downloads/torrent/confirm", { ...body,
          preview_id: torrentPreview.preview_id, selected_ids: torrentFiles });
        if (!editing && /\.torrent(?:[?#]|$)/i.test(form.uri)) throw new Error("请先点击解析种子链接并选择文件");
        if (!editing) return post("/downloads", body);
        const saved = await put(`/downloads/${initial.id}`, body);
        if (retry) await post(`/downloads/${initial.id}/action`, { action: "retry" });
        return saved;
      },
      editing ? (retry ? "设置已保存，正在重试" : "下载设置已保存") : "下载已加入队列",
    );
    if (result) (onSubmitted || onClose)();
  }
  async function torrent(file?: File) {
    if (!file) return;
    const body = new FormData();
    body.append("file", file);
    const result = await run(async () => {
      const res = await fetch("/api/v1/downloads/torrent", {
        method: "POST",
        headers: { "X-Anitrick-Request": "1" },
        body,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail);
      return data;
    }, "");
    if (result) {
      setForm({ ...form, uri: result.uri, title: result.filename || result.name, resource_type: "auto" });
      setTorrentPreview(result); setTorrentFiles(result.files.map((f: Row) => f.id));
    }
  }
  return (
    <Dialog
      title={editing ? "修改下载设置" : "添加下载"}
      description={form.work_title || ""}
      open
      onClose={onClose}
    >
      <form onSubmit={submit} className="form-stack">
        {editing && initial.error && <div className="form-error">上次失败：{initial.error}</div>}
        {isTorrent ? (
          <div className="callout">{form.title || "已上传种子"}</div>
        ) : <Field label="资源地址">
          <textarea
            required
            disabled={remoteLocked}
            value={form.uri}
            onChange={(e) => set("uri", e.target.value)}
            placeholder="粘贴磁链、种子地址、HTTP 或播放页链接"
            rows={3}
          />
        </Field>}
        <label className="upload-link">
          或选择 .torrent 种子文件
          <input
            type="file"
            accept=".torrent"
            disabled={remoteLocked || busy}
            onChange={(e) => torrent(e.target.files?.[0])}
          />
        </label>
        {!isTorrent && /^https?:/i.test(form.uri) && <Button type="button" variant="outline" disabled={busy || remoteLocked} onClick={async () => {
          const result = await run(() => post("/downloads/torrent/preview", { url: form.uri }), "");
          if (result) { setForm({ ...form, uri: result.uri, title: result.name, resource_type: "auto" });
            setTorrentPreview(result); setTorrentFiles(result.files.map((f: Row) => f.id)); }
        }}>解析种子链接</Button>}
        {torrentPreview && <TorrentFiles files={torrentPreview.files} selected={torrentFiles} onChange={setTorrentFiles} />}
        <Field label="任务名称">
          <input
            value={form.title}
            onChange={(e) => set("title", e.target.value)}
            placeholder="留空时使用手动下载"
          />
        </Field>
        <div className="form-grid">
          <Field label="下载器">
            <select
              required={needsDownloader}
              disabled={remoteLocked}
              value={form.downloader_id}
              onChange={(e) => set("downloader_id", e.target.value)}
            >
              <option value="">{needsDownloader ? "请选择下载器" : "内置下载"}</option>
              {downloaders.map((d) => (
                <option key={d.id} value={d.id} disabled={!d.enabled}>
                  {d.name} · {d.kind}{!d.enabled ? " · 已停用" : ""}
                </option>
              ))}
            </select>
          </Field>
          <Field label="资源类型">
            <select
              disabled={remoteLocked || isTorrent || form.uri.startsWith("magnet:")}
              value={form.resource_type}
              onChange={(e) => set("resource_type", e.target.value)}
            >
              <option value="auto">自动识别</option>
              <option value="page">播放页 · 解析后下载</option>
              <option value="hls">HLS 流媒体</option>
              <option value="http">HTTP 直链</option>
            </select>
          </Field>
          <Field label="归档媒体库">
            <select
              value={form.library_id}
              onChange={(e) => set("library_id", e.target.value)}
            >
              <option value="">仅下载，暂不归档</option>
              {libraries.map((l) => (
                <option key={l.id} value={l.id}>
                  {l.name}
                </option>
              ))}
            </select>
          </Field>
          {form.work_id && form.work_kind !== "movie" && (
            <>
              <Field label="季号">
                <input
                  type="number"
                  min="0"
                  value={form.season}
                  placeholder="请确认目标季"
                  onChange={(e) => set("season", e.target.value)}
                />
              </Field>
              {form.episode_end !== "" && form.episode_end != null && (
                <Field label="结束集号（合集）">
                  <input
                    type="number"
                    min={form.episode || 0}
                    value={form.episode_end}
                    onChange={(e) => set("episode_end", e.target.value)}
                  />
                </Field>
              )}
              <Field label="集号">
                <input
                  type="number"
                  min="0"
                  value={form.episode}
                  onChange={(e) => set("episode", e.target.value)}
                  placeholder="电影留空"
                />
              </Field>
            </>
          )}
        </div>
        {remoteLocked && <div className="callout">远端仍有此任务，可修改归档设置并重试。需要更换下载器或资源时，请先移除任务并保留文件。</div>}
        {needsDownloader && !downloaders.some((d) => d.enabled) && (
          <div className="form-error">请先在设置中添加下载器。</div>
        )}
        <p className="muted">
          {!form.library_id
            ? "仅下载"
            : autoArchive
              ? "完成后自动归档"
              : "完成后待整理"}
        </p>
        <div className="dialog-footer">
          <Button type="button" variant="outline" onClick={onClose}>
            取消
          </Button>
          {editing && <Button disabled={busy} variant="outline" type="submit" value="save">保存设置</Button>}
          <Button disabled={busy || (!!torrentPreview && !torrentFiles.length)} type="submit" value="retry">
            <Download size={16} />
            {busy ? "正在处理…" : editing ? "保存并重试" : "开始下载"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

export function SubscriptionForm({
  work,
  onClose,
  initial,
}: {
  work: Row;
  onClose: () => void;
  initial?: Row;
}) {
  const { data: downloaders = [] } = useQuery({
    queryKey: ["downloaders"],
    queryFn: ({ signal }) => api<Row[]>("/downloaders", { signal }),
  });
  const { data: libraries = [] } = useQuery({
    queryKey: ["libraries"],
    queryFn: ({ signal }) => api<Row[]>("/libraries", { signal }),
  });
  const { data: feeds = [] } = useQuery({
    queryKey: ["feeds"],
    queryFn: ({ signal }) => api<Row[]>("/feeds", { signal }),
  });
  const [form, setForm] = useState<Row>({
      work_id: work.id,
      downloader_id: "",
      library_id: work.library_id || "",
      season: 1,
      interval_minutes: 30,
      enabled: true,
      ...initial,
    }),
    [filters, setFilters] = useState<Row>(
      initial?.filters || {
        include: "",
        exclude: "",
        resolution: "",
        group: "",
        feed_ids: [],
      },
    ),
    [advanced, setAdvanced] = useState(false),
    { run, busy } = useAction();
  const set = (k: string, v: any) => setForm({ ...form, [k]: v });
  async function submit(e: FormEvent) {
    e.preventDefault();
    const payload = {
      work_id: work.id,
      downloader_id: form.downloader_id,
      library_id: form.library_id,
      season: Number(form.season),
      interval_minutes: Number(form.interval_minutes),
      enabled: form.enabled,
      filters,
    };
    const result = await run(
      () =>
        initial?.id
          ? put(`/subscriptions/${initial.id}`, payload)
          : post("/subscriptions", payload),
      "追番规则已保存",
    );
    if (result) onClose();
  }
  return (
    <Dialog
      title={initial?.id ? "编辑追番" : "开始追番"}
      description={work.title}
      open
      onClose={onClose}
    >
      <form onSubmit={submit} className="form-stack">
        <div className="form-grid">
          <Field label="目标季">
            <input
              type="number"
              min="0"
              value={form.season}
              onChange={(e) => set("season", e.target.value)}
            />
          </Field>
          <Field label="检查间隔（分钟）">
            <input
              type="number"
              min="5"
              value={form.interval_minutes}
              onChange={(e) => set("interval_minutes", e.target.value)}
            />
          </Field>
          <Field label="下载器">
            <select
              required
              value={form.downloader_id}
              onChange={(e) => set("downloader_id", e.target.value)}
            >
              <option value="">请选择</option>
              {downloaders.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="归档媒体库">
            <select
              required
              value={form.library_id}
              onChange={(e) => set("library_id", e.target.value)}
            >
              <option value="">请选择</option>
              {libraries
                .filter((l) => l.kind === work.kind)
                .map((l) => (
                  <option key={l.id} value={l.id}>
                    {l.name}
                  </option>
                ))}
            </select>
          </Field>
        </div>
        <Field label="RSS 来源" hint="未勾选时使用所有启用的来源">
          <div className="checkbox-group">
            {feeds.map((f) => (
              <CheckBox
                key={f.id}
                label={f.name}
                checked={filters.feed_ids?.includes(f.id) || false}
                onChange={(v) =>
                  setFilters({
                    ...filters,
                    feed_ids: v
                      ? [...(filters.feed_ids || []), f.id]
                      : (filters.feed_ids || []).filter(
                          (id: string) => id !== f.id,
                        ),
                  })
                }
              />
            ))}
            {!feeds.length && (
              <small>尚未添加 RSS，可先保存规则后到设置中添加。</small>
            )}
          </div>
        </Field>
        <Field
          label="包含关键词"
          hint="多个关键词以英文逗号分隔，全部满足才下载；留空时匹配作品名称"
        >
          <input
            value={filters.include || ""}
            onChange={(e) =>
              setFilters({ ...filters, include: e.target.value })
            }
          />
        </Field>
        <div className="form-grid">
          <Field label="字幕组">
            <input
              value={filters.group || ""}
              onChange={(e) =>
                setFilters({ ...filters, group: e.target.value })
              }
              placeholder="不限"
            />
          </Field>
          <Field label="清晰度">
            <select
              value={filters.resolution || ""}
              onChange={(e) =>
                setFilters({ ...filters, resolution: e.target.value })
              }
            >
              <option value="">不限</option>
              <option>1080p</option>
              <option>2160p</option>
              <option>720p</option>
            </select>
          </Field>
        </div>
        <Button
          type="button"
          variant="ghost"
          onClick={() => setAdvanced(!advanced)}
        >
          <SlidersHorizontal size={16} />
          高级规则
        </Button>
        {advanced && (
          <>
            <Field label="排除关键词">
              <input
                value={filters.exclude || ""}
                onChange={(e) =>
                  setFilters({ ...filters, exclude: e.target.value })
                }
                placeholder="多个词以英文逗号分隔"
              />
            </Field>
            <Field
              label="集数偏移"
              hint="例如来源第 13 集对应本季第 1 集，填写 -12"
            >
              <input
                type="number"
                value={filters.episode_offset || 0}
                onChange={(e) =>
                  setFilters({
                    ...filters,
                    episode_offset: Number(e.target.value),
                  })
                }
              />
            </Field>
          </>
        )}
        <CheckBox
          label="启用自动追番与归档"
          checked={form.enabled}
          onChange={(v) => set("enabled", v)}
        />
        <div className="dialog-footer">
          <Button type="button" variant="outline" onClick={onClose}>
            取消
          </Button>
          <Button disabled={busy} type="submit">
            保存追番
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

export { ResourceBrowser } from "./resource-browser";

export function MatchDialog({
  files,
  work,
  initialCandidate,
  seasonOnly,
  onMatched,
  onClose,
}: {
  files: Row[];
  work?: Row;
  initialCandidate?: Row;
  seasonOnly?: number;
  onMatched?: (work: Row) => void;
  onClose: () => void;
}) {
  const [query, setQuery] = useState(
      initialCandidate?.title || work?.title || files[0]?.parsed?.title || "",
    ),
    [provider, setProvider] = useState(initialCandidate?.provider || (seasonOnly != null ? "bangumi" : work?.metadata_source?.provider) || "bangumi"),
    [targetSeason, setTargetSeason] = useState(String(seasonOnly ?? work?.metadata_source?.season ?? files[0]?.season ?? 1)),
    [kind, setKind] = useState(initialCandidate?.kind || work?.kind || files[0]?.kind || "tv"),
    [groupId, setGroupId] = useState(work?.id || ""),
    [newConfirmed, setNewConfirmed] = useState(false),
    [replaceSubject, setReplaceSubject] = useState(""),
    [episodeOffset, setEpisodeOffset] = useState(""),
    [direct, setDirect] = useState(""),
    [candidates, setCandidates] = useState<Row[]>([]),
    [recommending, setRecommending] = useState(false),
    [recommendationError, setRecommendationError] = useState(""),
    [selected, setSelected] = useState<Row | null>(null),
    [filePage, setFilePage] = useState(1),
    [mapped, setMapped] = useState(
      files.map((f) => ({
        id: f.id,
        name: f.path.split(/[\\/]/).pop(),
        path: f.path,
        season: f.season ?? "",
        episode: f.episode ?? "",
        episode_end: f.episode_end ?? "",
      })),
    ),
    { run, busy } = useAction();
  const [phase, setPhase] = useState<"search" | "detail" | "save" | null>(null);
  const queryClient = useQueryClient();
  const groups = useQuery({ queryKey: ["works", "binding"], queryFn: ({ signal }) => api<Row[]>("/works", { signal }), enabled: !work });
  const groupDetail = useQuery({ queryKey: ["work", groupId, "binding"],
    queryFn: ({ signal }) => api<Row>(`/works/${groupId}?compact=true`, { signal }), enabled: !work && !!groupId });
  const targetWork = work || groupDetail.data;
  const sourceSeason = targetWork?.season_sources?.[targetSeason];
  const legacyId = targetWork?.seasons?.find((s: Row) => s.number === Number(targetSeason))?.external_ids?.bangumi;
  const parts: Row[] = sourceSeason?.parts || (sourceSeason?.external_id ? [sourceSeason] : legacyId ? [{ external_id: legacyId }] : []);
  function selectDetail(data: Row) {
    setSelected(data); setReplaceSubject(""); setEpisodeOffset("");
    setNewConfirmed(!data.group_matches?.length);
    if (!work) {
      const match = data.group_matches?.length === 1 ? data.group_matches[0] : null;
      setGroupId(match && !match.candidate ? match.work_id : "");
      if (match) setTargetSeason(match.season != null ? String(match.season) : "");
    }
  }
  useEffect(() => {
    if (!initialCandidate) return;
    const controller = new AbortController();
    setRecommending(true);
    api<Row>(`/metadata/${initialCandidate.provider}/${initialCandidate.external_id}?kind=${kind}`, { signal: controller.signal })
      .then(data => { setCandidates([data]); selectDetail(data); })
      .catch(error => { if (!controller.signal.aborted) setRecommendationError(error.message); })
      .finally(() => { if (!controller.signal.aborted) setRecommending(false); });
    return () => controller.abort();
  }, [initialCandidate, kind]);
  useEffect(() => {
    if (initialCandidate) return;
    const initialQuery = work?.title || files[0]?.parsed?.title;
    if (!initialQuery) return;
    const controller = new AbortController();
    setRecommending(true);
    setRecommendationError("");
    api<Row[]>(
      `/metadata/search?provider=${provider}&kind=${kind}&q=${encodeURIComponent(initialQuery)}`,
      { signal: controller.signal },
    )
      .then(setCandidates)
      .catch((error) => {
        if (!controller.signal.aborted) setRecommendationError(error.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setRecommending(false);
      });
    return () => controller.abort();
  }, [provider, kind, work?.title, files[0]?.parsed?.title]);
  async function search(e: FormEvent) {
    e.preventDefault();
    setPhase("search");
    const data = await run(
      () =>
        direct
          ? api(`/metadata/${provider}/${direct}?kind=${kind}`).then((r) => [r])
          : api(
              `/metadata/search?provider=${provider}&kind=${kind}&q=${encodeURIComponent(query)}`,
            ),
      "", [],
    );
    setPhase(null);
    if (data) setCandidates(data);
  }
  async function choose(item: Row) {
    setPhase("detail");
    const data = await run(
      () => api(`/metadata/${item.provider}/${item.external_id}?kind=${kind}`),
      "", [],
    );
    setPhase(null);
    if (data) selectDetail(data);
  }
  async function save() {
    if (!selected) return;
    setPhase("save");
    const result = await run(
      () =>
        post("/metadata/import", {
          provider: selected.provider,
          season: Number(targetSeason),
          external_id: selected.external_id,
          kind,
          work_id: work?.id || groupId || undefined,
          allow_new: newConfirmed,
          binding_mode: replaceSubject ? "replace" : "add",
          replace_subject: replaceSubject || undefined,
          episode_offset: episodeOffset === "" ? undefined : Number(episodeOffset),
          library_id: work?.library_id,
          files: mapped.map((f) => ({
            id: f.id,
            season: kind === "tv" && f.season !== "" ? Number(f.season) : null,
            episode: kind === "tv" && f.episode !== "" ? Number(f.episode) : null,
            episode_end: f.episode_end === "" ? null : Number(f.episode_end),
          })),
        }),
      "已匹配",
    );
    setPhase(null);
    if (result) {
      void queryClient.invalidateQueries({ queryKey: ["discover"] });
      onClose(); onMatched?.(result);
    }
  }
  return (
    <Dialog
      title={seasonOnly != null ? "绑定季度条目" : "匹配"}
      open
      onClose={onClose}
      wide
    >
      <form className="search-toolbar" onSubmit={search}>
        <select
          aria-label="元数据来源"
          disabled={busy || seasonOnly != null}
          value={provider}
          onChange={(e) => {
            setProvider(e.target.value);
            setCandidates([]);
            setSelected(null);
          }}
        >
          <option value="tmdb">TMDB</option>
          <option value="bangumi">Bangumi</option>
        </select>
        <select
          aria-label="媒体类型"
          disabled={busy || seasonOnly != null}
          value={kind}
          onChange={(e) => {
            setKind(e.target.value);
            setSelected(null);
            setCandidates([]);
          }}
        >
          <option value="tv">剧集</option>
          <option value="movie">电影</option>
        </select>
        <input
          aria-label="作品名称"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="作品名称"
        />
        <input
          className="id-input"
          aria-label="外部 ID"
          value={direct}
          onChange={(e) => setDirect(e.target.value)}
          placeholder="或直接填 ID"
        />
        <Button disabled={busy}>
          <Search size={16} />
          {phase === "search" ? "搜索中…" : "查找"}
        </Button>
      </form>
      <div className="matching-layout">
        <section>
          <div className="mapping-heading"><h3>
            原文件 <span>{files.length}</span>
          </h3>{kind === "tv" && files.length > 0 && <Button size="sm" variant="outline" disabled={busy} onClick={async () => {
            const result = await run(() => post<Row[]>("/files/path-mappings", { file_ids: files.map(f => f.id) }), "", []);
            if (result) {
              const hints = new Map(result.map(item => [item.id, item]));
              setMapped(values => values.map(item => {
                const hint = hints.get(item.id);
                return hint ? { ...item, season: hint.season ?? "", episode: hint.episode ?? "", episode_end: hint.episode_end ?? "" } : item;
              }));
            }
          }}>按路径识别</Button>}</div>
          {mapped.map((f, i) => ({ f, i })).slice((filePage - 1) * 10, filePage * 10).map(({ f, i }) => (
            <div className="mapping-file" key={f.id}>
              <FileVideo size={17} />
              <p title={f.path}>{f.name}<small className="mapping-directory">{f.path.split(/[\\/]/).slice(-3, -1).join(" / ")}</small></p>
              {kind === "tv" && (
                <div className="episode-inputs">
                  <label>
                    季
                    <input
                      type="number"
                      min="0"
                      value={f.season}
                      placeholder="待确认"
                      onChange={(e) =>
                        setMapped(
                          mapped.map((x, n) =>
                            n === i
                              ? { ...x, season: e.target.value === "" ? "" : Number(e.target.value) }
                              : x,
                          ),
                        )
                      }
                    />
                  </label>
                  <label>
                    集
                    <input
                      type="number"
                      min="0"
                      value={f.episode}
                      placeholder="待确认"
                      onChange={(e) =>
                        setMapped(
                          mapped.map((x, n) =>
                            n === i
                              ? { ...x, episode: e.target.value === "" ? "" : Number(e.target.value) }
                              : x,
                          ),
                        )
                      }
                    />
                  </label>
                  <label><input type="checkbox" checked={f.episode_end !== ""} onChange={e => setMapped(mapped.map((x, n) => n === i ? { ...x, episode_end: e.target.checked ? String(f.episode) : "" } : x))} /> 多集文件</label>
                  {f.episode_end !== "" && <label>
                    结束集号
                    <input
                      type="number"
                      min={f.episode}
                      value={f.episode_end}
                      placeholder="单集留空"
                      onChange={(e) =>
                        setMapped(
                          mapped.map((x, n) =>
                            n === i ? { ...x, episode_end: e.target.value } : x,
                          ),
                        )
                      }
                    />
                  </label>}
                </div>
              )}
            </div>
          ))}
          <Pagination page={filePage} total={mapped.length} size={10} onChange={setFilePage} />
          {!files.length && (
            <p className="muted">无待匹配文件</p>
          )}
        </section>
        <section>
          <h3>候选作品</h3>
          {recommendationError && (
            <p className="form-error">{recommendationError}</p>
          )}
          {busy || recommending ? (
            <Loading text={phase === "detail" ? "正在获取作品资料…" : phase === "save" ? "正在保存…" : "搜索中…"} />
          ) : candidates.length ? (
            candidates.map((c) => (
              <button
                className={`candidate ${selected?.external_id === c.external_id ? "selected" : ""}`}
                key={c.external_id}
                disabled={busy}
                onClick={() => choose(c)}
              >
                <Poster url={c.poster} title={c.title} />
                <div>
                  <strong>{c.title}</strong>
                  <small>{c.original_title}</small>
                  <span>
                    {c.year || "年份未知"} · {c.provider.toUpperCase()}{" "}
                    {c.external_id}
                  </span>
                </div>
                {selected?.external_id === c.external_id && <Check size={17} />}
              </button>
            ))
          ) : (
            <div className="mini-empty">
              <Search size={25} />
              <p>通过名称或 ID 查找候选作品</p>
            </div>
          )}
        </section>
        <section>
          <h3>确认对应关系</h3>
          {selected ? (
            <>
              <div className="selected-work">
                <Poster url={selected.poster} title={selected.title} />
                <h4>{selected.title}</h4>
                <span>
                  {selected.year} · {selected.provider.toUpperCase()}
                </span>
              </div>
              <div className="id-pills">
                {Object.entries(selected.external_ids || {}).map(
                  ([key, value]) => (
                    <Badge key={key}>
                      {key} : {String(value)}
                    </Badge>
                  ),
                )}
              </div>
              <p className="clamped">{selected.overview}</p>
              {selected.related_warning && <p className="muted">{selected.related_warning}</p>}
              {kind === "tv" && <>
                {!work && <Field label="所属作品"><select value={groupId || (newConfirmed ? "new" : "")} onChange={e => {
                  setGroupId(e.target.value === "new" ? "" : e.target.value); setNewConfirmed(e.target.value === "new");
                  setReplaceSubject(""); setEpisodeOffset("");
                  const match = selected.group_matches?.find((m: Row) => m.work_id === e.target.value);
                  if (match?.season != null) setTargetSeason(String(match.season));
                }}>
                  <option value="" disabled>请选择</option><option value="new">新作品</option>{groups.data?.filter(w => w.kind === "tv" && w.confirmed).map(w => <option key={w.id} value={w.id}>{w.title}</option>)}
                </select></Field>}
                {selected.group_matches?.some((m: Row) => !m.exact && !m.candidate) && <p className="muted">发现 Bangumi 前传 / 续集关联，请确认所属作品与季号。</p>}
                {selected.group_matches?.filter((m: Row) => m.candidate).map((m: Row) => <p className="muted" key={m.work_id}>可能对应《{m.title}》：{m.reason}，请确认所属作品。</p>)}
              </>}
              {selected.provider === "bangumi" && kind === "tv" && <>
                <Field label="目标季"><input type="number" min="0" max="999" value={targetSeason} disabled={seasonOnly != null} onChange={e => { setTargetSeason(e.target.value); setReplaceSubject(""); setEpisodeOffset(""); }} /></Field>
                {parts.length > 0 && !parts.some(p => p.external_id === selected.external_id) && <Field label="绑定方式"><select value={replaceSubject} onChange={e => setReplaceSubject(e.target.value)}>
                  <option value="">追加条目</option>{parts.map(p => <option key={p.external_id} value={p.external_id}>替换 Bangumi {p.external_id}</option>)}
                </select></Field>}
                <Field label="集数偏移"><input type="number" min="-9999" max="9999" placeholder={String(parts.find(p => p.external_id === (replaceSubject || selected.external_id))?.episode_offset ?? 0)} value={episodeOffset} onChange={e => setEpisodeOffset(e.target.value)} /></Field>
                <p className="muted">本地集号 = 来源集号 + 偏移。例如下半部从第 1 集开始，填 12 对应本地第 13 集。</p>
              </>}
              {selected.seasons?.length > 0 && (
                <div className="season-summary">
                  {selected.seasons.map((s: Row) => (
                    <span key={s.number}>
                      S{String(s.number).padStart(2, "0")} · {s.title}
                    </span>
                  ))}
                </div>
              )}
              {selected.source_episodes?.length > 0 && (
                <div className="callout">
                  {selected.source_episodes.length} 集
                </div>
              )}
            </>
          ) : (
            <div className="mini-empty">
              <ArrowRight size={25} />
              <p>选择候选后，核对海报、ID 和季集</p>
            </div>
          )}
        </section>
      </div>
      <div className="dialog-footer">
        <Button variant="outline" onClick={onClose}>
          取消
        </Button>
        <Button disabled={!selected || busy || (kind === "tv" && !work && !groupId && !newConfirmed) || (selected.provider === "bangumi" && kind === "tv" && targetSeason === "")} onClick={save}>
          <Check size={16} />
          {phase === "save" ? "正在保存…" : "确认匹配"}
        </Button>
      </div>
    </Dialog>
  );
}
