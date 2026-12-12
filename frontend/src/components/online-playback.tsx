import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ChevronLeft, ChevronRight, RefreshCw } from "lucide-react";
import { api, post, type Row } from "../api";
import { Button } from "./ui/button";
import { Empty, ErrorState, Field, Loading } from "./shared";
import { Pagination } from "./pagination";
import { SourceSearch } from "./source-search";
import { VideoPlayer } from "./video-player";
import { SourceImport } from "./source-import";
import { sameWebsite, sourceBindingUrl, websiteSourceLabel, websiteSources } from "../lib/website-sources";

export default function PlaybackPage() {
  const [params] = useSearchParams(), location = useLocation(), navigate = useNavigate();
  const workId = params.get("work") || "", title = params.get("title") || "";
  const storageKey = params.get("context")?.startsWith("anitrick:watch:") ? params.get("context")! : `anitrick:watch:${workId || params.get("subject") || title}`;
  const tmdb = params.get("tmdb") || /^anitrick:watch:tmdb:(?:movie|tv):(\d+)$/.exec(storageKey)?.[1] || "";
  const progress = useQuery({ queryKey: ["watch-progress", storageKey],
    queryFn: ({ signal }) => api<Row>(`/playback/progress/state?context=${encodeURIComponent(storageKey)}`, { signal }),
    retry: false, staleTime: 0, gcTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false });
  function back() {
    if (location.state?.returnTo) navigate(-1);
    else navigate(workId ? "/" : tmdb || storageKey.startsWith("anitrick:watch:vod:") ? "/discover?tab=cinema" : "/discover", { replace: true });
  }
  if (progress.isLoading) return <main className="watch-page"><Loading /></main>;
  const initialSource = params.get("rule") && params.get("source") ? { mode: "website", source: { rule_id: params.get("rule"), source: params.get("source"), rule_name: params.get("source_name") || "", title, poster: params.get("poster") || "", kind: params.get("kind") || "" } } : undefined;
  const saved = progress.data?.progress;
  const requestedSeason = /^\d+$/.test(params.get("season") || "") ? Number(params.get("season")) : undefined;
  const requestedEpisode = /^\d+$/.test(params.get("episode") || "") ? Number(params.get("episode")) : undefined;
  const savedSelection = requestedEpisode != null || (requestedSeason != null && saved?.selection?.season !== requestedSeason)
    ? { ...initialSource, season: requestedSeason } : saved?.selection || initialSource;
  return <WatchScreen key={`${storageKey}:${requestedSeason}:${requestedEpisode}`} work={{ id: workId, title, target_season: requestedSeason, target_episode: requestedEpisode, subject: params.get("subject") || "", tmdb, poster: saved?.selection?.poster || params.get("poster") || "", kind: saved?.selection?.kind || params.get("kind") || "" }} storageKey={storageKey} savedSelection={savedSelection} generation={progress.data?.generation || 0} localFallback={!!progress.error} onBack={back} />;
}

function WatchScreen({ work, storageKey, savedSelection, generation, localFallback, onBack }: { work: Row; storageKey: string; savedSelection?: Row; generation: number; localFallback: boolean; onBack: () => void }) {
  const lastGeneration = useRef(generation);
  const prefKey = storageKey + ":preferences";
  const [prefs,setPrefs] = useState(() => {
    try { return { intro:0, outro:0, auto:true, ...JSON.parse(localStorage.getItem(prefKey) || "{}") }; }
    catch { return {intro:0,outro:0,auto:true}; }
  });
  const clock = useRef(0), transfer = useRef(0);
  function configure(key:string,value:number|boolean) {
    const next={...prefs,[key]:value};
    setPrefs(next);
    try { localStorage.setItem(prefKey,JSON.stringify(next)); } catch { /* Private browsing */ }
  }
  const [resume] = useState<Row>(() => {
    if (savedSelection) return savedSelection;
    if (!localFallback) return {};
    try { return JSON.parse(localStorage.getItem(storageKey) || sessionStorage.getItem(storageKey) || "null") || {}; } catch { return {}; }
  });
  const [initialized, setInitialized] = useState(false), [searching, setSearching] = useState(false);
  const [importIntent, setImportIntent] = useState<"collect" | "download" | null>(null);
  const [source, setSource] = useState<Row | null>(resume.source || null), [mode, setMode] = useState(resume.mode || "local");
  const [season, setSeason] = useState(resume.season ?? 1), [road, setRoad] = useState(resume.road ?? 0);
  const sourceSeason = source?.season ?? source?.target_season ?? (work.id ? season : undefined);
  const binding = useQuery({ queryKey: ["source-binding", source?.rule_id, source?.source, work.id, sourceSeason],
    queryFn: ({ signal }) => api<Row | null>(sourceBindingUrl(source!, work.id, sourceSeason), { signal }), enabled: !!source });
  const workId = work.id || binding.data?.work_id || "";
  const detail = useQuery({ queryKey: ["work", workId], queryFn: ({ signal }) => api<Row>(`/works/${workId}?compact=true`, { signal }), enabled: !!workId });
  const [episodeKey, setEpisodeKey] = useState(resume.episodeKey || ""), [page, setPage] = useState(resume.page || 1);
  const [pendingEpisode, setPendingEpisode] = useState<{ season: number; number: number } | null>(work.target_episode == null ? null : { season: work.target_season ?? 1, number: work.target_episode });
  const [needsChoice, setNeedsChoice] = useState(resume.awaiting_episode ? "请选择剧集" : "");
  const [playing, setPlaying] = useState<Row | null>(null), [error, setError] = useState(""), [resolving, setResolving] = useState(false), [retry, setRetry] = useState(0);
  const title = detail.data?.title || work.title || "播放";
  const files: Row[] = (detail.data?.files || []).filter((f: Row) => f.state !== "missing").sort((a: Row, b: Row) => (a.season ?? 1) - (b.season ?? 1) || (a.episode ?? 0) - (b.episode ?? 0));
  const seasons = [...new Set<number>(files.map(f => f.season ?? 1))];
  const savedSources = websiteSources(detail.data);
  useEffect(() => {
    const previous = document.title;
    document.title = `${title} · AniTrack`;
    window.scrollTo(0, 0);
    return () => { document.title = previous; };
  }, [title]);
  useEffect(() => {
    if (initialized || (workId && !detail.data)) return;
    const local = (detail.data?.files || []).filter((f: Row) => f.state !== "missing" && (work.target_season == null || f.season === work.target_season));
    const preferred = savedSources.find(item => item.season === work.target_season && sameWebsite(item, resume.source));
    const saved = preferred ? {...preferred,road:resume.road ?? preferred.road} : work.target_season == null ? savedSources[0] : savedSources.find(item => item.season === work.target_season);
    if (work.target_episode != null) {
      const matches = local.filter((f: Row) => f.episode != null && f.episode <= work.target_episode && (f.episode_end ?? f.episode) >= work.target_episode);
      if (matches.length === 1) {
        setMode("local"); setSeason(matches[0].season); setEpisodeKey(matches[0].id); setPendingEpisode(null);
        setPage(Math.floor(files.filter(f => f.season === matches[0].season).findIndex(f => f.id === matches[0].id) / 20) + 1);
      } else if (saved && matches.length === 0) { setMode("website"); setSource(saved); setRoad(saved.road || 0); setSeason(saved.season); }
      else { setPendingEpisode(null); setNeedsChoice("无法唯一定位这一集，请选择剧集"); setMode(local.length ? "local" : "website"); setSearching(!local.length); }
    } else if (resume.mode === "website" && resume.source?.rule_id && resume.source?.source) setMode("website");
    else if (local.length) {
      const previous = local.find((f: Row) => f.id === resume.episodeKey);
      setMode("local");
      setSeason(previous?.season ?? (local.some((f: Row) => (f.season ?? 1) === resume.season) ? resume.season : Math.min(...local.map((f: Row) => f.season ?? 1))));
    } else if (saved) { setMode("website"); setSource(saved); setRoad(saved.road || 0); setSeason(saved.season ?? 1); }
    else { setMode("website"); setSearching(true); }
    setInitialized(true);
  }, [initialized, workId, detail.data, resume]);
  const roads = useQuery({ queryKey: ["playback-roads", source?.rule_id, source?.source, workId, sourceSeason],
    queryFn: ({ signal }) => api<Row[]>(`/rules/${source!.rule_id}/chapters?${new URLSearchParams({ source: source!.source, ...(workId ? { work_id: workId } : {}), ...(sourceSeason != null ? { season: String(sourceSeason) } : {}) })}`, { signal }), enabled: !!source && mode === "website" });
  const episodes: Row[] = mode === "local" ? files.filter(f => (f.season ?? 1) === season).map(f => ({ ...f, title: f.episode != null ? `第 ${f.episode}${f.episode_end ? `–${f.episode_end}` : ""} 集` : f.path.split(/[\\/]/).pop() })) : roads.data?.[road]?.episodes || [];
  const episode = Math.max(0, episodes.findIndex(item => (item.id || item.url) === episodeKey));
  const selected = pendingEpisode || needsChoice ? undefined : episodes[episode], currentPage = Math.min(page, Math.max(1, Math.ceil(episodes.length / 20)));
  useEffect(() => {
    if (!pendingEpisode || mode !== "website" || !roads.data) return;
    const matches = episodes.map((entry, index) => ({ entry, index })).filter(({ entry }) => entry.local_season === pendingEpisode.season && entry.local_episode === pendingEpisode.number);
    if (matches.length === 1) {
      const { entry, index } = matches[0];
      setEpisodeKey(entry.id || entry.url); setPage(Math.floor(index / 20) + 1); setNeedsChoice("");
    } else setNeedsChoice(`无法定位第 ${pendingEpisode.season} 季第 ${pendingEpisode.number} 集，请选择剧集`);
    setPendingEpisode(null);
  }, [pendingEpisode, mode, roads.data, episodes]);
  useEffect(() => {
    if (!initialized) return;
    try { localStorage.setItem(storageKey, JSON.stringify({ mode, source, season, road, episodeKey: selected?.id || selected?.url || episodeKey, page, awaiting_episode: !!needsChoice || !!pendingEpisode })); } catch { /* Server progress remains available. */ }
  }, [initialized, storageKey, mode, source, season, road, episodeKey, page, selected?.id, selected?.url, needsChoice, pendingEpisode]);
  const selection = !initialized || searching || !selected ? "" : JSON.stringify(mode === "local" ? { file: selected.id } : {
    rule_id: source!.rule_id, source: source!.source, road, road_name: roads.data?.[road]?.name, episode, episode_url: selected.url, episode_id: selected.id || "",
  });
  useEffect(() => {
    let active = true, sessionId = "";
    function release() {
      if (!sessionId) return;
      const id = sessionId;
      sessionId = "";
      api(`/playback/sessions/${id}/close`, { method: "POST", keepalive: true }).catch(() => {});
    }
    window.addEventListener("pagehide", release);
    setPlaying(null); setError(""); setResolving(!!selection);
    if (selection) {
      const input = JSON.parse(selection);
      if (input.file) { setPlaying({ url: `/api/v1/playback/files/${input.file}`, type: "auto", key: input.file }); setResolving(false); }
      else post<Row>("/playback/resolve", input).then(result => {
        sessionId = result.session_id;
        if (active) setPlaying({ ...result, key: `${input.rule_id}:${input.episode_id || input.episode_url}` });
        else release();
      }).catch(e => { if (active) setError(e.message); }).finally(() => { if (active) setResolving(false); });
    }
    return () => { active = false; window.removeEventListener("pagehide", release); release(); };
  }, [selection, retry]);
  function resetEpisode() { transfer.current=0; clock.current=0; setEpisodeKey(""); setPage(1); setPendingEpisode(null); setNeedsChoice(""); }
  function choose(index: number) { transfer.current=0; clock.current=0; setEpisodeKey(episodes[index].id || episodes[index].url); setPage(Math.floor(index / 20) + 1); setPendingEpisode(null); setNeedsChoice(""); }
  function preserveEpisode() {
    const number = mode === "local" ? selected?.episode : selected?.local_episode;
    const localSeason = mode === "local" ? selected?.season : selected?.local_season;
    if (number != null && localSeason != null) { transfer.current=clock.current; setPendingEpisode({ season: localSeason, number }); }
    else if (!pendingEpisode && selected) {
      transfer.current=clock.current;
      if (work.kind!=="movie" && detail.data?.kind!=="movie") setNeedsChoice("无法确认对应集数，请选择剧集");
    }
    setEpisodeKey(""); setPage(1);
  }
  function pick(next: Row) { preserveEpisode(); setSource(next); setMode("website"); setRoad(next.road || 0); setSeason(next.season ?? next.target_season ?? season); setSearching(false); }
  function neighbor(direction: -1 | 1): number | undefined {
    if (!selected) return;
    const first = mode === "local" ? selected.episode : selected.local_episode;
    const last = mode === "local" ? selected.episode_end ?? first : first;
    const currentSeason = mode === "local" ? selected.season : selected.local_season;
    if (!Number.isInteger(first) || first <= 0 || currentSeason == null) return;
    const matches = episodes.map((entry, index) => ({ entry, index })).filter(({ entry }) => {
      const start = mode === "local" ? entry.episode : entry.local_episode;
      const end = mode === "local" ? entry.episode_end ?? start : start;
      return (mode === "local" ? entry.season : entry.local_season) === currentSeason && start > 0
        && (direction === 1 ? start === last + 1 : end === first - 1);
    });
    return matches.length === 1 ? matches[0].index : undefined;
  }
  const recovery = useRef({ key: "", attempts: 0 });
  function recoverPlayback(message: string, network = false) {
    if (mode !== "website" || !selected || !navigator.onLine || !network) {
      setError(message);
      return;
    }
    const key = JSON.stringify([source?.rule_id, source?.source, selected.local_season, selected.local_episode ?? selected.url]);
    if (recovery.current.key !== key) recovery.current = { key, attempts: 0 };
    const attempt = recovery.current.attempts++;
    if (attempt === 0) {
      transfer.current = clock.current;
      setRetry(value => value + 1);
      return;
    }
    if (attempt === 1 && selected.local_season != null && selected.local_episode != null) {
      const alternate = roads.data?.findIndex((item, index) => index !== road &&
        item.episodes.filter((entry: Row) => entry.local_season === selected.local_season &&
          entry.local_episode === selected.local_episode).length === 1 &&
        item.episodes.some((entry: Row) => entry.local_season === selected.local_season &&
          entry.local_episode === selected.local_episode && entry.url !== selected.url));
      if (alternate != null && alternate >= 0) {
        preserveEpisode();
        setRoad(alternate);
        return;
      }
    }
    setError(message);
  }
  const previousEpisode = neighbor(-1), nextEpisode = neighbor(1);
  return <main className="watch-page">
    <header className="watch-header">
      <Button variant="ghost" onClick={onBack}><ArrowLeft size={19} />返回</Button>
      <h1>{title}</h1>
      {mode === "website" && source && !searching && <div className="toolbar-actions">{!workId && <Button variant="outline" onClick={() => setImportIntent("collect")}>录入</Button>}<Button variant="outline" onClick={() => setImportIntent("download")}>下载</Button></div>}
      {searching && (source || files.length > 0) && <Button variant="outline" onClick={() => { if (!source) setMode("local"); setSearching(false); }}>返回播放</Button>}
    </header>
    {detail.error && !initialized ? <div className="watch-message"><ErrorState error={detail.error} retry={() => detail.refetch()} /></div> : !initialized ? <div className="watch-message"><Loading /></div> : searching ? <section className="watch-search"><h2>选择来源</h2><SourceSearch title={title === "播放" ? "" : title} scope={work.tmdb || storageKey.startsWith("anitrick:watch:vod:") ? "vod" : "website"} onSelect={pick} /></section> : <div className="watch-layout">
      <section className="watch-main" aria-label="播放">
        <div className="watch-stage">
          {playing ? <VideoPlayer url={playing.url} type={playing.type} storageKey={playing.key} contextKey={storageKey}
            prefs={prefs} startAt={transfer.current} onTime={time=>{clock.current=time; transfer.current=0;}}
            onFinish={nextEpisode == null ? undefined : ()=>choose(nextEpisode)}
            initialGeneration={lastGeneration.current} onRegistered={id => { lastGeneration.current = id; }}
            selection={{ mode, source, season, road, episodeKey: selected?.id || selected?.url || episodeKey, page,
              work_id: workId, subject: work.subject, title, poster: detail.data?.poster || source?.poster || work.poster || "", kind: detail.data?.kind || source?.kind || work.kind || "", episode_title: selected?.title || "" }} onError={recoverPlayback} /> : <div className="playback-placeholder" role="status">{resolving ? "解析中…" : error ? "暂时无法播放" : "等待选集"}</div>}
        </div>
        {error && <div className="playback-error" role="alert"><span>{error}</span><Button variant="outline" size="sm" onClick={() => setRetry(value => value + 1)}>重试</Button></div>}
        <div className="watch-now"><div><h2>{selected?.title || "播放"}</h2>{mode === "website" && source?.rule_name && <span>{source.rule_name}</span>}</div>
          <div className="toolbar-actions"><Button variant="outline" disabled={previousEpisode == null} onClick={() => previousEpisode != null && choose(previousEpisode)}><ChevronLeft size={16} />上一集</Button><Button variant="outline" disabled={nextEpisode == null} onClick={() => nextEpisode != null && choose(nextEpisode)}>下一集<ChevronRight size={16} /></Button></div>
        </div>
        <div className="toolbar-actions watch-options">
          <label><input type="checkbox" checked={prefs.auto} onChange={e=>configure("auto",e.target.checked)}/> 自动连播</label>
          {(["intro","outro"] as const).map(key=><label key={key}>{key==="intro"?"跳过片头":"跳过片尾"} <input type="number" min={0} max={600} value={prefs[key]} onChange={e=>configure(key,Math.min(600, Math.max(0, Number(e.target.value))))}/> 秒</label>)}
        </div>
      </section>
      <aside className="watch-sidebar" aria-label="选集">
        <div className="watch-source-toolbar"><div className="tabs compact">
          {files.length > 0 && <button className={mode === "local" ? "active" : ""} onClick={() => { setMode("local"); resetEpisode(); }}>本地</button>}
          <button className={mode === "website" ? "active" : ""} onClick={() => { setMode("website"); setSearching(!source); resetEpisode(); }}>在线播放</button>
        </div><Button size="sm" variant="ghost" onClick={() => {transfer.current=clock.current; setSearching(true);}}><RefreshCw size={14} />换源</Button></div>
        {mode === "local" ? <Field label="季"><select value={season} onChange={e => { setSeason(Number(e.target.value)); resetEpisode(); }}>{seasons.map(s => <option key={s} value={s}>{s === 0 ? "特别篇" : `第 ${s} 季`}</option>)}</select></Field> : <Field label="线路"><select value={road} onChange={e => { preserveEpisode(); setRoad(Number(e.target.value)); }}>{roads.data?.map((r, i) => <option key={i} value={i}>{r.name}</option>)}</select></Field>}
        {mode === "website" && savedSources.length > 1 && <Field label="已录入来源"><select value={savedSources.findIndex(item => item.season === season && sameWebsite(item, source))} onChange={e => {
          const item = savedSources[Number(e.target.value)]; if (item) pick(item);
        }}><option value={-1} disabled>请选择</option>{savedSources.map((item, index) => <option key={index} value={index}>{websiteSourceLabel(item)}</option>)}</select></Field>}
        {needsChoice && <p className="form-error" role="status">{needsChoice}</p>}
        <div className="watch-episode-heading"><h2>剧集</h2><span>{episodes.length}</span></div>
        {mode === "website" && roads.isLoading ? <Loading /> : roads.error && mode === "website" ? <ErrorState error={roads.error} retry={() => roads.refetch()} /> : !episodes.length ? <Empty title="暂无剧集" description="" /> : <div className="playback-episodes">{episodes.slice((currentPage - 1) * 20, currentPage * 20).map((item, index) => <button key={item.id || item.url || index} title={item.title} aria-current={selected && episode === (currentPage - 1) * 20 + index ? "true" : undefined} className={selected && episode === (currentPage - 1) * 20 + index ? "active" : ""} onClick={() => choose((currentPage - 1) * 20 + index)}>{item.title}</button>)}</div>}
        <Pagination page={currentPage} total={episodes.length} onChange={setPage} />
      </aside>
    </div>}
    {importIntent && source && <SourceImport source={{ ...source, work_id: workId || source.work_id, kind: detail.data?.kind || work.kind || source.kind,
      metadata_identity: work.tmdb ? { provider: "tmdb", external_id: work.tmdb, title } : work.subject ? { provider: "bangumi", external_id: work.subject, title } : undefined,
      title, road, requested_episode_id: selected?.id || selected?.url, target_season: sourceSeason ?? binding.data?.target_season,
      library_id: binding.data?.library_id || detail.data?.library_id }} intent={importIntent} onClose={() => setImportIntent(null)} />}
  </main>;
}
