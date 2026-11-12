import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, post, type Row } from "../api";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";
import { ErrorState, Field, Loading, Poster, useAction } from "./shared";
import { ResourceBrowser } from "./resource-browser";
import { Pagination } from "./pagination";
import { EpisodeOffset } from "./episode-offset";
import { sameWebsite, sourceBindingUrl, websiteSourceLabel, websiteSources } from "../lib/website-sources";

export function SourceImport({ source, intent = "collect", onClose, onCollected }: {
  source: Row; intent?: "collect" | "download"; onClose: () => void; onCollected?: (work: Row) => void;
}) {
  const [kind, setKind] = useState(source.work_kind || source.kind || "tv"), [season, setSeason] = useState(String(source.target_season ?? 1));
  const [library, setLibrary] = useState(source.library_id || ""), [workId, setWorkId] = useState(source.work_id || "");
  const [provider, setProvider] = useState(source.metadata_identity?.provider || "tmdb"), [q, setQ] = useState(source.title || ""), [candidates, setCandidates] = useState<Row[]>(source.metadata_identity ? [source.metadata_identity] : []);
  const [candidate, setCandidate] = useState<Row | null>(source.metadata_identity || null), [downloadWork, setDownloadWork] = useState<Row | null>(null);
  const [episodeOffset, setEpisodeOffset] = useState("");
  const [sourceOffset, setSourceOffset] = useState("");
  const [mappingPending, setMappingPending] = useState(false);
  const [newConfirmed, setNewConfirmed] = useState(false);
  const [chosenBinding, setChosenBinding] = useState<Row | null>(null);
  const [candidatePage, setCandidatePage] = useState(1);
  const [matching, setMatching] = useState(false), [candidateError, setCandidateError] = useState("");
  const [collecting, setCollecting] = useState<"collect" | "download" | null>(null);
  const { run, busy } = useAction(["source-binding", "source-picker", "work", "works", "files", "summary", "downloads", "cinema-recommendations"]);
  const libraries = useQuery({ queryKey: ["libraries"], queryFn: ({ signal }) => api<Row[]>("/libraries", { signal }) });
  const works = useQuery({ queryKey: ["works", "binding"], queryFn: ({ signal }) => api<Row[]>("/works", { signal }) });
  const binding = useQuery({ queryKey: ["source-binding", source.rule_id, source.source, source.work_id, source.target_season],
    queryFn: ({ signal }) => api<Row | null>(sourceBindingUrl(source, source.work_id, source.target_season), { signal }) });
  const boundId = chosenBinding?.work_id || source.work_id || binding.data?.work_id;
  const bound = useQuery({ queryKey: ["work", boundId], queryFn: ({ signal }) => api<Row>(`/works/${boundId}?compact=true`, { signal }), enabled: !!boundId });
  const selectedWork = (works.data || []).find(w => w.id === workId);
  const selectedLibrary = library || selectedWork?.library_id || "";
  function selectCandidate(detail: Row) {
    setCandidate(detail); setNewConfirmed(!detail.group_matches?.length); setEpisodeOffset(""); setSourceOffset("");
    if (detail.group_matches?.length === 1 && !detail.group_matches[0].candidate) {
      const match = detail.group_matches[0];
      setWorkId(match.work_id);
      if (detail.provider === "bangumi" && kind === "tv") setSeason(match.season != null ? String(match.season) : "");
    }
  }
  useEffect(() => {
    const item = source.metadata_identity;
    if (!item || boundId || source.work_id) return;
    const controller = new AbortController();
    setMatching(true); setCandidateError("");
    api<Row>(`/metadata/${item.provider}/${item.external_id}?kind=${kind}`, { signal: controller.signal })
      .then(selectCandidate)
      .catch(error => { if (!controller.signal.aborted) setCandidateError(error.message); })
      .finally(() => { if (!controller.signal.aborted) setMatching(false); });
    return () => controller.abort();
  }, [source.metadata_identity, boundId, kind]);
  async function collect(download: boolean) {
    setCollecting(download ? "download" : "collect");
    const result = await run(() => post<Row>("/resources/collect", { rule_id: source.rule_id, source: source.source,
      kind, season: Number(season), library_id: selectedLibrary, work_id: workId || undefined,
      provider, external_id: candidate?.external_id || "", allow_new: newConfirmed, episode_offset: episodeOffset === "" ? undefined : Number(episodeOffset),
      source_episode_offset: sourceOffset === "" ? undefined : Number(sourceOffset), road: source.road || 0, source_title: (source.title || "").slice(0, 100) }), download ? "" : "已录入");
    setCollecting(null);
    if (!result) return;
    if (download) setDownloadWork(result);
    else { onClose(); onCollected?.(result); }
  }
  const ready = !mappingPending && !!(selectedLibrary && (selectedWork?.confirmed || candidate) && (kind === "movie" || season !== "") && !matching && !candidateError && (workId || !candidate?.group_matches?.length || newConfirmed));
  const target = downloadWork || bound.data;
  const targetSeason = chosenBinding?.target_season ?? source.target_season ?? binding.data?.target_season ?? Number(season);
  const saved = websiteSources(target).find(item => item.season === targetSeason && sameWebsite(item, source)) || chosenBinding?.binding || binding.data?.binding;
  const initialSource = saved ? { ...source, ...saved, road: source.road ?? saved.road } : source;
  const showImport = !target && !binding.isLoading && !(boundId && bound.isLoading) && !binding.error && !bound.error && (!binding.data?.ambiguous || chosenBinding);
  const footer = showImport ? <div className="dialog-footer source-import-footer"><Button variant="outline" disabled={busy || !ready} onClick={() => collect(false)}>{collecting === "collect" ? "正在录入…" : "录入"}</Button><Button disabled={busy || !ready} onClick={() => collect(true)}>{collecting === "download" ? "正在录入…" : intent === "download" ? "下一步" : "下载"}</Button></div> : undefined;
  return <Dialog title={source.title || "录入"} open onClose={onClose} wide panel footer={footer} bodyClassName={target ? "dialog-body-flush" : ""}>
    {binding.isLoading || (boundId && bound.isLoading) ? <Loading /> : binding.error || bound.error ? <ErrorState error={binding.error || bound.error} retry={() => { binding.refetch(); bound.refetch(); }} /> : binding.data?.ambiguous && !chosenBinding ?
      <Field label="选择所属季"><select value="" onChange={e => setChosenBinding(binding.data!.bindings[Number(e.target.value)])}>
        <option value="" disabled>请选择</option>{binding.data.bindings.map((item: Row, index: number) => <option key={index} value={index}>{item.work_title} · {websiteSourceLabel(item.binding)}</option>)}
      </select></Field> : target ?
      <ResourceBrowser inline work={{ ...target, library_id: saved?.library_id || binding.data?.library_id || source.library_id || target.library_id,
        metadata_source: { ...target.metadata_source, season: targetSeason } }}
        initialSource={initialSource} onSubmitted={onClose} /> : <>
      <div className="form-grid">
        <Field label="入库类型"><select value={kind} onChange={e => { setKind(e.target.value); setWorkId(""); setLibrary(""); setCandidates([]); setCandidate(null); }}><option value="tv">剧集</option><option value="movie">电影</option></select></Field>
        <Field label="媒体库"><select value={selectedLibrary} onChange={e => setLibrary(e.target.value)}><option value="">请选择</option>{libraries.data?.filter(l => l.kind === kind).map(l => <option key={l.id} value={l.id}>{l.name}</option>)}</select></Field>
        <Field label="关联作品"><select value={workId || (newConfirmed || !candidate?.group_matches?.length ? "new" : "")} onChange={e => {
          const identity = e.target.value === "new" ? "" : e.target.value;
          setWorkId(identity); setNewConfirmed(e.target.value === "new");
          const match = candidate?.group_matches?.find((m: Row) => m.work_id === identity);
          if (match?.season != null) setSeason(String(match.season));
          if ((provider !== "bangumi" || kind !== "tv") && !match && identity) setCandidate(null);
        }}><option value="" disabled>请选择</option><option value="new">新作品</option>{works.data?.filter(w => w.kind === kind && w.confirmed).map(w => <option key={w.id} value={w.id}>{w.title}{w.year ? ` (${w.year})` : ""}</option>)}</select></Field>
        {kind === "tv" && <Field label="目标季"><input type="number" min="0" max="999" value={season} onChange={e => setSeason(e.target.value)} /></Field>}
        {kind === "tv" && provider === "bangumi" && <Field label="元数据集数偏移"><input type="number" min="-9999" max="9999" placeholder="0" value={episodeOffset} onChange={e => setEpisodeOffset(e.target.value)} /></Field>}
        {kind === "tv" && <EpisodeOffset onPendingChange={setMappingPending} label="资源集数对应" value={sourceOffset || (provider === "bangumi" ? episodeOffset || "0" : "0")} onChange={setSourceOffset} />}
      </div>
      {candidate?.group_matches?.filter((m: Row) => m.candidate).map((m: Row) => <p className="muted" key={m.work_id}>可能对应《{m.title}》：{m.reason}，请确认关联作品。</p>)}
      {(libraries.error || works.error) && <ErrorState error={libraries.error || works.error} retry={() => { libraries.refetch(); works.refetch(); }} />}
      {matching && <Loading text="正在确认作品归属…" />}
      {candidateError && <p className="form-error">{candidateError}</p>}
      {!workId && <section className="source-import-match"><h3>匹配</h3>
        <form className="search-toolbar" onSubmit={async e => { e.preventDefault(); setCandidate(null); setCandidatePage(1);
          const result = await run(() => api<Row[]>(`/metadata/search?provider=${provider}&kind=${kind}&q=${encodeURIComponent(q)}`), "", []);
          if (result) setCandidates(result);
        }}><select aria-label="匹配来源" value={provider} onChange={e => { setProvider(e.target.value); setCandidate(null); setCandidates([]); }}><option value="tmdb">TMDB</option><option value="bangumi">Bangumi</option></select><input aria-label="匹配作品名称" value={q} onChange={e => setQ(e.target.value)} required /><Button disabled={busy}>{busy && !collecting ? "搜索中…" : "搜索"}</Button></form>
        <div className="source-card-grid">{candidates.slice((candidatePage - 1) * 6, candidatePage * 6).map(item => <button key={item.external_id} className="source-card" disabled={busy || matching} aria-pressed={candidate?.external_id === item.external_id} onClick={async () => {
          const detail = await run(() => api<Row>(`/metadata/${item.provider}/${item.external_id}?kind=${kind}`), "", []);
          if (detail) { setCandidateError(""); selectCandidate(detail); }
        }}><Poster title={item.title} url={item.poster} /><strong>{item.title}{item.year ? ` (${item.year})` : ""}</strong></button>)}</div>
        <Pagination page={candidatePage} total={candidates.length} size={6} onChange={setCandidatePage} />
      </section>}
    </>}
  </Dialog>;
}
