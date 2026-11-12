import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useInfiniteQuery, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowDownToLine,
  ArrowLeft,
  ArrowRight,
  BellPlus,
  CalendarDays,
  Check,
  ChevronRight,
  Clapperboard,
  Compass,
  FolderOpen,
  FolderSync,
  Grid2X2,
  List,
  Plus,
  Play,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Sparkles,
} from "lucide-react";
import { api, post, put, pageItems, workPagination, type WorkPage, type Row, type Work, type LibraryPageResult } from "../api";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { ActionMenu } from "../components/ui/action-menu";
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
import {
  MatchDialog,
  ResourceBrowser,
} from "../components/dialogs";
import { WebsiteSubscriptionForm } from "../components/resource-browser";
import { bytes } from "../lib/utils";
import { websiteSources } from "../lib/website-sources";
import { WorkSources } from "../components/work-sources";
import { OrganizationGroups } from "../components/organization-groups";
import { Pagination } from "../components/pagination";
import { CinemaPanel } from "./Cinema";
import { DiscoveryCard } from "../components/discovery-card";
import { saveDiscoveryState, useDiscoveryScroll } from "../lib/discovery-state";

import { usePlaybackNavigation } from "../lib/playback";

export function LibraryPage({ onOpen }: { onOpen: (id: string) => void }) {
  const play = usePlaybackNavigation();
  const [params, setParams] = useSearchParams(),
    [status, setStatus] = useState(""),
    [view, setView] = useState("grid"),
    { run, busy } = useAction();
  const q = params.get("q") || "",
    libraryId = params.get("library") || "",
    page = Math.max(1, Math.min(1000000, Math.floor(Number(params.get("page")) || 1))),
    works = useQuery({
      queryKey: ["works", "page", q, libraryId, status, page],
      queryFn: ({ signal }) =>
        api<LibraryPageResult | Work[]>(
          `/works?q=${encodeURIComponent(q)}&library_id=${encodeURIComponent(libraryId)}&status=${status}&page=${page}`, { signal },
        ),
      refetchInterval: query => query.state.data && !Array.isArray(query.state.data) && query.state.data.updating ? 3000 : 60000,
    });
  const { data: libraries = [] } = useQuery({
    queryKey: ["libraries"],
    queryFn: ({ signal }) => api<Row[]>("/libraries", { signal }),
  });
  const [libraryPicker, setLibraryPicker] = useState(false);
  const pagination = works.data && !Array.isArray(works.data) ? works.data : undefined;
  const items = Array.isArray(works.data) ? works.data : pagination?.items || [];
  const total = pagination?.total ?? items.length;
  function changePage(value: number) {
    const next = new URLSearchParams(params);
    if (value > 1) next.set("page", String(value));
    else next.delete("page");
    setParams(next);
  }
  function selectLibrary(id: string) {
    const next = new URLSearchParams(params);
    next.delete("page");
    if (id) next.set("library", id);
    else next.delete("library");
    setParams(next);
  }
  async function scan(id: string) {
    await run(
      () => post(`/libraries/${id}/scan`),
      "扫描任务已开始，可在右上角查看进度",
    );
    setLibraryPicker(false);
  }
  return (
    <>
      <PageHead
        title="媒体库"
        description=""
        actions={
          <>
            <Button
              variant="outline"
              onClick={() =>
                libraryId
                  ? scan(libraryId)
                  : libraries.length === 1
                  ? scan(libraries[0].id)
                  : setLibraryPicker(true)
              }
              disabled={busy}
            >
              <RefreshCw size={16} />
              扫描媒体
            </Button>
            <Button asChild>
              <Link to="/settings">
                <Plus size={17} />
                添加媒体库
              </Link>
            </Button>
          </>
        }
      />
      <div className="section-toolbar">
        <div className="tabs library-tabs" role="tablist" aria-label="媒体库">
          <button role="tab" aria-selected={!libraryId} className={!libraryId ? "active" : ""} onClick={() => selectLibrary("")}>
            全部作品 {!libraryId && works.data && <span>{total}</span>}
          </button>
          {libraries.map((library) => (
            <button
              key={library.id}
              role="tab"
              aria-selected={libraryId === library.id}
              className={libraryId === library.id ? "active" : ""}
              onClick={() => selectLibrary(library.id)}
            >
              {library.name}
              {libraryId === library.id && works.data && <span>{total}</span>}
            </button>
          ))}
        </div>
        <div className="toolbar-actions">
          <select
            aria-label="媒体状态"
            value={status}
            onChange={(e) => { setStatus(e.target.value); changePage(1); }}
          >
            <option value="">所有状态</option>
            <option value="missing">待补全</option>
            <option value="unmatched">待匹配</option>
          </select>
          <div className="segmented">
            <button
              aria-label="海报视图"
              className={view === "grid" ? "active" : ""}
              onClick={() => setView("grid")}
            >
              <Grid2X2 size={17} />
            </button>
            <button
              aria-label="列表视图"
              className={view === "list" ? "active" : ""}
              onClick={() => setView("list")}
            >
              <List size={18} />
            </button>
          </div>
        </div>
      </div>
      {q && <p className="search-caption">搜索「{q}」的结果</p>}
      {works.isLoading ? (
        <Loading />
      ) : works.error ? (
        <ErrorState error={works.error} retry={() => works.refetch()} />
      ) : !items.length ? (
        <Empty
          title={
            q || status || libraryId
              ? "没有符合条件的作品"
              : "你的媒体库，等待第一个故事"
          }
          description={
            q || status || libraryId
              ? "调整搜索或筛选条件，看看其他作品。"
              : "添加媒体目录并扫描，海报、季集和收录进度就会出现在这里。"
          }
          action={
            <Button asChild variant="outline">
              <Link to="/settings">
                <FolderOpen size={17} />
                连接媒体目录
              </Link>
            </Button>
          }
        />
      ) : (
        <div className={view === "grid" ? "poster-grid" : "work-list"}>
          {items.map((work) => (
            <article className="work-card" key={work.id}>
              <div className="poster-actions-wrap">
              <button className="work-cover" onClick={() => onOpen(work.id)}>
                <Poster url={work.poster} title={work.title} />
                <span className="cover-shade" />
                {work.rating != null && (
                  <span className="rating">★ {work.rating.toFixed(1)}</span>
                )}
                <span className="cover-label">
                  {!work.confirmed
                    ? "待匹配"
                    : work.missing
                      ? `缺 ${work.missing} 集`
                      : work.file_count
                        ? "已收录"
                        : "待收录"}
                </span>
              </button>
              <div className="poster-actions"><button onClick={() => play(work)}><Play size={14} />播放</button><button onClick={() => onOpen(work.id)}>详情</button></div>
              </div>
              <div className="work-caption">
                <button onClick={() => onOpen(work.id)}>
                  <h3>{work.title}</h3>
                </button>
                <p>
                  {work.year || "年份待匹配"}
                  <span>·</span>
                  {work.kind === "movie"
                    ? "电影"
                    : work.total
                      ? `${work.collected} / ${work.total} 集`
                      : `${work.file_count} 个文件`}
                </p>
                {work.total > 0 && (
                  <div className="progress-track">
                    <i
                      style={{
                        width: `${(work.collected / work.total) * 100}%`,
                      }}
                    />
                  </div>
                )}
              </div>
            </article>
          ))}
        </div>
      )}
      {pagination && <Pagination page={pagination.page} total={pagination.total} size={pagination.page_size} onChange={changePage} />}
      <Dialog
        title="扫描媒体库"
        open={libraryPicker}
        onClose={() => setLibraryPicker(false)}
      >
        {libraries.map((l) => (
          <button className="choice-row" key={l.id} onClick={() => scan(l.id)}>
            <FolderOpen size={20} />
            <div>
              <strong>{l.name}</strong>
              <small>{l.path}</small>
            </div>
            <ChevronRight size={18} />
          </button>
        ))}
        {!libraries.length && (
          <Empty
            title="还没有媒体目录"
            description="先在设置中添加媒体库，再开始扫描。"
            action={
              <Button asChild>
                <Link to="/settings" onClick={() => setLibraryPicker(false)}>
                  前往设置
                </Link>
              </Button>
            }
          />
        )}
      </Dialog>
    </>
  );
}

import { WorkUpscale } from "../components/upscale";

export function WorkDetail({
  id,
  initialSeason,
  onClose,
}: {
  id: string;
  initialSeason?: number;
  onClose: () => void;
}) {
  const play = usePlaybackNavigation();
  const navigate = useNavigate();
  const query = useQuery({
      queryKey: ["work", id],
      queryFn: ({ signal }) => api<Row>(`/works/${id}?compact=true`, { signal }),
      refetchInterval: query => (query.state.data?.updating || query.state.data?.episodes?.some((e: Row) => e.state === "downloading")) ? 5000 : 60000,
    }),
    work = query.data;
  const [tab, setTab] = useState("episodes"),
    [season, setSeason] = useState<number | null>(initialSeason ?? null),
    [match, setMatch] = useState(false),
    [seasonMatch, setSeasonMatch] = useState<number | null>(null),
    [upscale, setUpscale] = useState(false),
    [organize, setOrganize] = useState(false),
    [filePage, setFilePage] = useState(1),
    [fileScope, setFileScope] = useState("season"),
    [episodePage, setEpisodePage] = useState(1),
    [resources, setResources] = useState(false),
    [requestedEpisode, setRequestedEpisode] = useState<{ season: number; number: number }>(),
    [selectedSource, setSelectedSource] = useState<Row | undefined>(),
    [follow, setFollow] = useState(false),
    [followSettings, setFollowSettings] = useState<Row | null>(null),
    [edit, setEdit] = useState(false),
    [draft, setDraft] = useState<Row>({}),
    [mappings, setMappings] = useState("[]"),
    { run, busy } = useAction();
  if (!work)
    return (
      <Dialog title="作品详情" open onClose={onClose} wide panel>
        {query.error ? <ErrorState error={query.error} /> : <Loading />}
      </Dialog>
    );
  const seasons = [
      ...new Set<number>([...work.episodes.map((e: Row) => e.season), ...work.seasons.map((s: Row) => s.number), ...websiteSources(work).map(item => item.season)]),
    ].sort((a, b) => a - b),
    currentSeason = season ?? seasons.find((s) => s > 0) ?? 1;
  const seasonEpisodes = work.episodes.filter((e: Row) => e.season === currentSeason);
  const seasonFiles = work.kind === "movie" || fileScope === "all" ? work.files : work.files.filter((file: Row) => file.season === currentSeason);
  const currentSeasonInfo = work.seasons.find((s: Row) => s.number === currentSeason);
  const seasonParts = (number: number): Row[] => {
    const source = work.season_sources?.[String(number)];
    const legacy = work.seasons.find((s: Row) => s.number === number)?.external_ids?.bangumi;
    return source?.parts || (source?.external_id ? [source] : legacy ? [{ external_id: legacy }] : []);
  };
  function partDescription(part: Row) {
    const ids = new Set((part.episodes || []).map((entry: Row) => String(entry.id)));
    const numbers = seasonEpisodes.filter((entry: Row) => ids.has(String(entry.external_ids?.bangumi))).map((entry: Row) => entry.number).sort((a: number, b: number) => a - b);
    const ranges: number[][] = [];
    for (const number of numbers) {
      const last = ranges.at(-1);
      if (last && last[1] + 1 === number) last[1] = number;
      else ranges.push([number, number]);
    }
    return ranges.length ? `本地第 ${ranges.map(([start, end]) => start === end ? start : `${start}–${end}`).join("、")} 集`
      : `来源第 ${Math.max(1, 1 - (part.episode_offset || 0))} 集 → 本地第 ${Math.max(1, 1 + (part.episode_offset || 0))} 集`;
  }
  const currentEpisodePage = Math.min(episodePage, Math.max(1, Math.ceil(seasonEpisodes.length / 40)));
  const followings: Row[] = (work.subscriptions || []).filter((s: Row) => s.kind === "kazumi" && s.season === currentSeason && s.enabled);
  const following = followings[0];
  const currentSources = websiteSources(work).filter(item => item.season === currentSeason);
  async function toggleFollow() {
    if (following) { setTab("follow"); return; }
    setSelectedSource(undefined);
    if (currentSources.length > 1) { setFollow(true); return; }
    const saved = currentSources[0];
    if (!saved) { setFollow(true); return; }
    const { work_id, library_id, season, ...binding } = saved;
    const result = await run(() => post("/subscriptions", { kind: "kazumi", work_id, library_id, season, binding, schedule_kind: "daily" }), "已追番");
    if (!result) setFollow(true);
  }
  return (
    <>
      <Dialog title="作品详情" open onClose={onClose} wide panel>
        <div className="work-detail-head">
          <Poster url={work.poster} title={work.title} />
          <div>
            <div className="id-pills">
              <Badge>{work.kind === "movie" ? "电影" : "剧集"}</Badge>
              <Badge>{work.year || "年份未知"}</Badge>
              {work.rating && <Badge>★ {work.rating.toFixed(1)}</Badge>}
            </div>
            <h2>{work.title}</h2>
            <p className="original-title">{work.original_title}</p>
            <p className="overview">
              {work.overview || "暂无简介"}
            </p>
            <div className="detail-actions">
              <Button variant="outline" onClick={() => play({ ...work, target_season: currentSeason })}><Play size={16} />播放</Button>
              <Button onClick={() => { setRequestedEpisode(undefined); setSelectedSource(work.website_bindings?.[String(currentSeason)]); setResources(true); }}>
                <ArrowDownToLine size={16} />
                补全资源
              </Button>
              {work.kind !== "movie" && !work.airing?.[String(currentSeason)]?.ended && <Button
                variant="outline"
                onClick={toggleFollow}
                disabled={!work.confirmed || busy}
              >
                <BellPlus size={16} />
                {following ? "已追番" : "追番"}
              </Button>}
              <ActionMenu items={[
                { label: "匹配", icon: <Search size={16} />, onSelect: () => setMatch(true) },
                { label: "AI 超分", icon: <Sparkles size={16} />, onSelect: () => setUpscale(true) },
                { label: "整理", icon: <FolderSync size={16} />, onSelect: () => setOrganize(true) },
              ]} />
            </div>
          </div>
        </div>
        <div className="tabs detail-tabs">
          <button
            className={tab === "episodes" ? "active" : ""}
            onClick={() => setTab("episodes")}
          >
            剧集
          </button>
          <button
            className={tab === "files" ? "active" : ""}
            onClick={() => setTab("files")}
          >
            文件 <span>{seasonFiles.length}</span>
          </button>
          <button
            className={tab === "metadata" ? "active" : ""}
            onClick={() => setTab("metadata")}
          >
            元数据
          </button>
          <button className={tab === "follow" ? "active" : ""} onClick={() => setTab("follow")}>来源管理</button>
        </div>
        {work.kind === "tv" && <div className="detail-season-context"><div className="tabs compact" role="group" aria-label="季度">
          {seasons.map(number => <button key={number} className={currentSeason === number ? "active" : ""} aria-pressed={currentSeason === number}
            onClick={() => { setSeason(number); setEpisodePage(1); setFilePage(1); setFileScope("season"); setSelectedSource(undefined); }}>{number === 0 ? "特别篇" : `第 ${number} 季`}</button>)}
        </div></div>}
        {tab === "follow" && <>
          <WorkSources work={work} season={currentSeason} onSettings={setFollowSettings} onChoose={(source, mode) => {
            setRequestedEpisode(undefined); setSelectedSource(source); if (mode === "follow") setFollow(true); else setResources(true);
          }} />
        </>}
        {tab === "episodes" && (
          <>
            <div className="episode-toolbar">
              <div className="legend">
                <span className="collected">已收录</span>
                <span className="missing">缺失</span>
                <span className="downloading">下载中</span>
                <span>未播出</span>
              </div>
            </div>
            {work.kind === "tv" && <div className="section-title season-identities">
              <div className="season-parts">
                {seasonParts(currentSeason).map((part, index) => <div key={part.external_id}><strong>{part.title || `季度条目 ${index + 1}`}</strong><small>{partDescription(part)}</small></div>)}
                {!seasonParts(currentSeason).length && currentSeasonInfo?.title && <strong>{currentSeasonInfo.title}</strong>}
              </div>
              <Button variant="outline" size="sm" onClick={() => setSeasonMatch(currentSeason)}>绑定季度条目</Button>
            </div>}
            {seasonEpisodes.length ? (
              <div className="episode-grid">
                {seasonEpisodes.slice((currentEpisodePage - 1) * 40, currentEpisodePage * 40).map((e: Row) => (
                    <button
                      key={e.id}
                      className={`episode episode-${e.state}`}
                      disabled={!["missing", "collected", "downloading"].includes(e.state) || (e.state === "downloading" && !e.download_id)}
                      onClick={() => {
                        if (e.state === "collected") play({ ...work, target_season: currentSeason, target_episode: e.number });
                        else if (e.state === "downloading" && e.download_id) { onClose(); navigate(`/downloads?task=${encodeURIComponent(e.download_id)}`); }
                        else if (e.state === "missing") { setRequestedEpisode({ season: currentSeason, number: e.number }); setSelectedSource(work.website_bindings?.[String(currentSeason)]); setResources(true); }
                      }}
                      title={`${e.title || `第 ${e.number} 集`} · ${e.air_date || "播出日期未知"}`}
                    >
                      <span>{String(e.number).padStart(2, "0")}</span>
                      <small>{e.title || `第 ${e.number} 集`}</small>
                      <Badge state={e.state} />
                      {e.metadata_pending && <small>资料待补齐</small>}
                    </button>
                  ))}
              </div>
            ) : (
              <Empty
                title={
                  work.kind === "movie" ? "电影收录信息" : "本季暂无分集"
                }
                description={
                  work.kind === "movie"
                    ? `当前关联 ${work.file_count} 个媒体文件。`
                    : ""
                }
              />
            )}
          </>
        )}
        {tab === "episodes" && <Pagination page={currentEpisodePage} total={seasonEpisodes.length} size={40} onChange={setEpisodePage} />}
        {tab === "files" && (
          <div className="table-wrap">
            {work.kind === "tv" && <Field label="文件范围"><select value={fileScope} onChange={e => { setFileScope(e.target.value); setFilePage(1); }}><option value="season">本季文件</option><option value="all">整部作品（含未分季文件）</option></select></Field>}
            <table>
              <thead>
                <tr>
                  <th>文件</th>
                  <th>季集</th>
                  <th>大小</th>
                  <th>分辨率</th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                {!seasonFiles.length && <tr><td colSpan={5} className="muted">{work.kind === "tv" && fileScope === "season" ? "本季暂无文件" : "暂无文件"}</td></tr>}
                {seasonFiles.slice((filePage - 1) * 20, filePage * 20).map((f: Row) => (
                  <tr key={f.id}>
                    <td className="path-cell">{f.path}</td>
                    <td>
                      {f.season != null ? `S${f.season} E${f.episode}` : "—"}
                    </td>
                    <td>{bytes(f.size)}</td>
                    <td>{f.media_info?.streams?.filter((s: Row) => s.codec_type === "video" && s.width && s.height).map((s: Row) => `${s.width}×${s.height}`).join(" / ") || "—"}</td>
                    <td>
                      <Badge state={f.state} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <Pagination page={filePage} total={seasonFiles.length} onChange={setFilePage} />
          </div>
        )}
        {tab === "metadata" && (
          <div className="metadata-content">
            <div className="id-pills">
              {Object.entries(work.external_ids).filter(([key, value]) => !(key === "bangumi" && work.kind === "tv" && work.seasons.some((s: Row) => s.external_ids.bangumi === value))).map(([key, value]) => <Badge key={key}>{key.toUpperCase()}{work.kind === "tv" ? key === "bangumi" ? "（旧条目，待确认季度）" : " 作品" : ""} {String(value)}</Badge>)}
            </div>
            <div className="section-title"><span>来源：{work.metadata_source?.provider === "tmdb" ? "TMDB" : work.metadata_source?.provider === "bangumi" ? "Bangumi" : "未匹配"}
              {work.metadata_refresh?.updated_at && <small> · {new Date(work.metadata_refresh.updated_at).toLocaleString()}</small>}</span>
              <Button variant="outline" disabled={busy || !work.metadata_source?.provider} onClick={() => run(() => post(`/works/${id}/refresh`), "已开始更新")}>更新</Button></div>
            {work.metadata_refresh?.error && <p className="form-error">{work.metadata_refresh.error}</p>}
            {work.kind === "tv" && <div className="table-wrap"><table><thead><tr><th>季度</th><th>TMDB 季度 ID</th><th>Bangumi 条目 ID</th><th /></tr></thead><tbody>
              {work.seasons.map((s: Row) => <tr key={s.id}><td>{s.number === 0 ? "特别篇" : `第 ${s.number} 季`}</td><td>{s.external_ids.tmdb || "—"}</td><td>{seasonParts(s.number).map(p => p.external_id).join("、") || "—"}</td><td><Button size="sm" variant="outline" onClick={() => setSeasonMatch(s.number)}>绑定</Button></td></tr>)}
            </tbody></table></div>}
            {work.related?.length > 0 && (
              <section>
                <h3>关联作品</h3>
                <div className="resource-list">
                  {work.related.map((item: Row) => (
                    <a
                      className="resource-row"
                      key={`${item.provider}:${item.external_id}`}
                      href={
                        item.provider === "bangumi"
                          ? `https://bgm.tv/subject/${encodeURIComponent(item.external_id)}`
                          : `https://www.themoviedb.org/${item.kind === "movie" ? "movie" : "tv"}/${encodeURIComponent(item.external_id)}`
                      }
                      target="_blank"
                      rel="noreferrer"
                    >
                      <Poster title={item.title} url={item.poster} />
                      <div>
                        <strong>{item.title}</strong>
                        <small>{item.relation || "关联作品"}</small>
                      </div>
                      <ArrowRight size={16} />
                    </a>
                  ))}
                </div>
              </section>
            )}
            <div className="section-title">
              <h3>身份与对应关系</h3>
              <Button
                variant="outline"
                onClick={() => {
                  setDraft({ ...work, external_ids: { ...work.external_ids } });
                  setMappings(
                    JSON.stringify(
                      work.mappings.map((m: Row) => ({
                        source: m.source,
                        source_episode: m.source_episode,
                        season: m.season,
                        episode: m.episode,
                      })),
                      null,
                      2,
                    ),
                  );
                  setEdit(true);
                }}
              >
                编辑 ID 与映射
              </Button>
            </div>
            {work.source_episodes?.length > 0 && (
              <details>
                <summary>
                  查看 Bangumi 来源分集（{work.source_episodes.length}）
                </summary>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>来源 ID</th>
                        <th>原编号</th>
                        <th>标题</th>
                        <th>播出日期</th>
                      </tr>
                    </thead>
                    <tbody>
                      {work.source_episodes.map((episode: Row) => (
                        <tr key={episode.id}>
                          <td>{episode.id}</td>
                          <td>{episode.number}</td>
                          <td>{episode.title}</td>
                          <td>{episode.air_date || "未知"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            )}
            {Object.keys(work.season_sources || {}).flatMap(number => seasonParts(Number(number)).map(item => <details key={`${number}:${item.external_id}`}>
              <summary>第 {number} 季 · Bangumi {item.external_id} 来源分集（{item.episodes.length}）</summary>
              <div className="table-wrap"><table><thead><tr><th>来源 ID</th><th>原编号</th><th>标题</th></tr></thead><tbody>{item.episodes.map((e: Row) => <tr key={e.id}><td>{e.id}</td><td>{e.number}</td><td>{e.title}</td></tr>)}</tbody></table></div>
            </details>))}
            {work.mappings.length ? (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>来源</th>
                      <th>原编号</th>
                      <th>入库编号</th>
                    </tr>
                  </thead>
                  <tbody>
                    {work.mappings.map((m: Row) => (
                      <tr key={m.id}>
                        <td>{m.source}</td>
                        <td>{m.source_episode}</td>
                        <td>
                          S{m.season} E{m.episode}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p>尚无自定义映射。</p>
            )}
          </div>
        )}
      </Dialog>
      {upscale && <Dialog title="AI 超分" open onClose={() => setUpscale(false)} wide><WorkUpscale work={work} onSubmitted={() => setUpscale(false)} /></Dialog>}
      {organize && <WorkOrganization work={work} onClose={() => setOrganize(false)} />}
      {match && (
        <MatchDialog
          files={work.files}
          work={work}
          onClose={() => setMatch(false)}
        />
      )}{" "}
      {seasonMatch != null && <MatchDialog files={[]} work={work} seasonOnly={seasonMatch} onClose={() => setSeasonMatch(null)} />}
      {resources && (
        <ResourceBrowser work={{ ...work, metadata_source: { ...work.metadata_source, season: currentSeason } }}
          initialSource={selectedSource} requestedEpisode={requestedEpisode} onClose={() => setResources(false)} onSubmitted={() => setResources(false)} />
      )}{" "}
      {follow && (
        <ResourceBrowser work={{ ...work, metadata_source: { ...work.metadata_source, season: currentSeason } }} initialSource={selectedSource} mode="follow" onClose={() => setFollow(false)} />
      )}
      {followSettings && <WebsiteSubscriptionForm item={followSettings} onClose={() => setFollowSettings(null)} />}
      <Dialog title="编辑作品资料" open={edit} onClose={() => setEdit(false)}>
        <div className="form-stack">
          <Field label="显示名称">
            <input
              value={draft.title || ""}
              onChange={(e) => setDraft({ ...draft, title: e.target.value })}
            />
          </Field>
          <div className="form-grid">
            {(work.kind === "tv" ? ["tmdb", "tvdb", "imdb"] : ["tmdb", "bangumi", "tvdb", "imdb"]).map((provider) => (
              <Field key={provider} label={`${provider.toUpperCase()} ID`}>
                <input
                  value={draft.external_ids?.[provider] || ""}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      external_ids: {
                        ...draft.external_ids,
                        [provider]: e.target.value,
                      },
                    })
                  }
                />
              </Field>
            ))}
          </div>
          <Field
            label="集数映射（JSON）"
            hint={
              '绝对集数示例：[{"source":"absolute","source_episode":"13","season":2,"episode":1}]'
            }
          >
            <textarea
              rows={7}
              value={mappings}
              onChange={(e) => setMappings(e.target.value)}
            />
          </Field>
          <div className="dialog-footer">
            <Button
              disabled={busy}
              onClick={async () => {
                const result = await run(async () => {
                  const parsed = JSON.parse(mappings);
                  await put(`/works/${id}`, {
                    title: draft.title,
                    external_ids: draft.external_ids,
                  });
                  await put(`/works/${id}/mappings`, parsed);
                  return true;
                });
                if (result) setEdit(false);
              }}
            >
              保存修改
            </Button>
          </div>
        </div>
      </Dialog>
    </>
  );
}

export function DiscoveryPage({ onOpen }: { onOpen: (id: string, season?: number) => void }) {
  const play = usePlaybackNavigation();
  const client = useQueryClient();
  const location = useLocation(), navigate = useNavigate(), searchPage = location.pathname === "/discover/search";
  const loadMore = useRef<HTMLDivElement>(null);
  const [params, setParams] = useSearchParams();
  const mode = params.get("tab") === "cinema" ? "cinema" : params.get("tab") === "calendar" ? "calendar" : "trending";
  function setMode(nextMode: string) {
    const next = new URLSearchParams(params);
    if (nextMode === "trending") next.delete("tab");
    else next.set("tab", nextMode);
    setParams(next);
  }
  const search = searchPage ? params.get("q") || "" : "";
  const day = params.has("day") ? Number(params.get("day")) : new Date().getDay() || 7, tag = params.get("tag") || "";
  function setFilter(key: string, value: string) { const next = new URLSearchParams(params); next.set(key, value); setParams(next, { replace: true }); }
  const [q, setQ] = useState(search),
    [selected, setSelected] = useState<Row | null>(null),
    [importCandidate, setImportCandidate] = useState<Row | null>(null),
    { run, busy } = useAction();
  useEffect(() => setQ(search), [search, mode]);
  const query = useInfiniteQuery({
    queryKey: ["discover", mode, search, day, tag],
    enabled: mode !== "cinema",
    initialPageParam: 0,
    getNextPageParam: (last: Row[], pages: Row[][]) => {
      if ((mode === "calendar" && !search) || !last.length) return undefined;
      const previous = new Set(pages.slice(0, -1).flat().map(item => item.external_id));
      return last.some(item => !previous.has(item.external_id)) ? pages.reduce((sum, items) => sum + items.length, 0) : undefined;
    },
    queryFn: ({ pageParam, signal }) =>
      api<Row[]>(
        `/discover?mode=${mode}&q=${encodeURIComponent(search)}&day=${day}&tag=${encodeURIComponent(mode === "trending" ? tag : "")}&offset=${pageParam}`, { signal },
      ),
    staleTime: 300000,
    gcTime: 30 * 60 * 1000,
    refetchOnMount: false,
  });
  useDiscoveryScroll(location.pathname + location.search, mode !== "cinema" && !!query.data);
  const pendingIds = [...new Set((query.data?.pages.flat() || []).filter(item => item.grouping_pending).map(item => item.external_id))];
  const associationBatches = Array.from({ length: Math.ceil(pendingIds.length / 24) }, (_, i) => pendingIds.slice(i * 24, i * 24 + 24));
  const associations = useQueries({ queries: associationBatches.map(ids => {
    return { queryKey: ["discover", "associations", ids], enabled: mode !== "cinema" && ids.length > 0,
      queryFn: ({ signal }: { signal: AbortSignal }) => api<Row[]>("/discover/associations", { method: "POST", body: JSON.stringify({ ids }), signal }),
      staleTime: 300000, retry: false };
  }) });
  const resolved = new Map(associations.flatMap(result => result.data || []).map(item => [item.external_id, item]));
  const discoveries = [...new Map((query.data?.pages.flat() || []).map(item => {
    const match = resolved.get(item.external_id);
    return [item.external_id, match ? { ...item, ...match, group_matches: match.group_matches?.length ? match.group_matches : item.group_matches } : item];
  })).values()];
  useEffect(() => {
    const target = loadMore.current;
    if (mode === "cinema" || !target || !query.hasNextPage || query.isFetching || query.isFetchNextPageError || selected) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) void query.fetchNextPage({ cancelRefetch: false });
    }, { rootMargin: "200px 0px" });
    observer.observe(target);
    return () => observer.disconnect();
  }, [mode, query.data, query.hasNextPage, query.isFetching, query.isFetchNextPageError, query.fetchNextPage, selected]);
  async function collect() {
    if (!selected) return;
    if (selected.kind !== "movie") {
      setImportCandidate(selected);
      setSelected(null);
      return;
    }
    const work = await run(
      () =>
        post("/metadata/import", {
          provider: selected.provider || "bangumi",
          external_id: selected.external_id,
          kind: selected.kind || "tv",
        }),
      "已加入媒体库",
    );
    if (work) {
      setSelected(null);
      onOpen(work.id);
    }
  }
  return (
    <>
      <PageHead
        title={searchPage ? "搜索" : "发现"}
        description=""
      />
      <div className="section-toolbar">
        {searchPage ? <Button variant="ghost" onClick={() => location.state?.returnTo ? navigate(-1) : navigate(mode === "cinema" ? "/discover?tab=cinema" : "/discover")}><ArrowLeft size={17} />返回</Button> : <div className="tabs">
          <button
            className={mode === "trending" ? "active" : ""}
            onClick={() => {
              setMode("trending");
            }}
          >
            <Sparkles size={16} />
            热门推荐
          </button>
          <button className={mode === "cinema" ? "active" : ""} onClick={() => setMode("cinema")}>
            <Clapperboard size={16} />
            影视
          </button>
          <button
            className={mode === "calendar" ? "active" : ""}
            onClick={() => {
              setMode("calendar");
            }}
          >
            <CalendarDays size={16} />
            放送时间表
          </button>
        </div>}
        <form
          className="inline-search"
          onSubmit={(e) => {
            e.preventDefault();
            if (!q.trim()) return;
            if (mode === "cinema") {
              saveDiscoveryState(`job:vod:${q.trim()}`, null);
              saveDiscoveryState(`pages:vod:${q.trim()}`, {});
              void client.resetQueries({ queryKey: ["source-search-job", "vod", q.trim()], exact: true });
            } else void client.resetQueries({ queryKey: ["discover", "trending", q.trim()] });
            navigate(`/discover/search?${new URLSearchParams({ tab: mode === "cinema" ? "cinema" : "trending", q: q.trim() })}`, { state: { returnTo: searchPage ? location.state?.returnTo : location.pathname + location.search } });
          }}
        >
          <Search size={17} />
          <input
            aria-label="搜索来源"
            placeholder={mode === "cinema" ? "电影、剧集名称" : "发现一部番剧…"}
            required
            maxLength={200}
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
          <Button size="sm" variant="ghost">
            搜索
          </Button>
        </form>
      </div>
      {mode === "cinema" ? <CinemaPanel onOpen={onOpen} onCollect={setSelected} search={searchPage ? search : undefined} /> : <>
      {mode === "trending" && !searchPage && <div className="discovery-categories"><div className="weekday-tabs">{["", "恋爱", "奇幻", "战斗", "日常", "搞笑", "科幻", "悬疑", "冒险", "运动", "音乐", "治愈"].map(value => <button key={value} className={tag === value ? "active" : ""} onClick={() => setFilter("tag", value)}>{value || "全部"}</button>)}</div></div>}
      {mode === "calendar" && !searchPage && (
        <div className="weekday-tabs">
          {["整周", "周一", "周二", "周三", "周四", "周五", "周六", "周日"].map(
            (name, i) => (
              <button
                className={day === i ? "active" : ""}
                key={i}
                onClick={() => setFilter("day", String(i))}
              >
                {name}
              </button>
            ),
          )}
        </div>
      )}
      {query.isLoading ? (
        <Loading />
      ) : query.error && !discoveries.length ? (
        <ErrorState error={query.error} retry={() => query.refetch()} />
      ) : !discoveries.length ? (
        <Empty
          title="暂时没有找到作品"
          description="试试其他名称，或切换推荐与时间表。"
          icon="search"
        />
      ) : (
        <div className="poster-grid discovery-grid">
          {discoveries.map((item: Row) => (
            <DiscoveryCard key={item.external_id} item={item} onPlay={() => play(item)} onOpen={() => item.work_id ? onOpen(item.work_id, item.group_matches?.find((match: Row) => match.exact && match.work_id === item.work_id)?.season ?? undefined) : item.group_matches?.length ? setImportCandidate(item) : setSelected(item)} />
          ))}
        </div>
      )}
      {query.hasNextPage && <div ref={loadMore} className="discovery-load-more">
        {query.isFetchingNextPage ? <span role="status">加载中…</span> : query.isFetchNextPageError && <><span>加载失败</span><Button variant="outline" onClick={() => query.fetchNextPage({ cancelRefetch: false })}>重试</Button></>}
      </div>}
      </>}
      <Dialog
        title="发现作品"
        open={!!selected}
        onClose={() => setSelected(null)}
      >
        {selected && (
          <>
            <div className="discovery-detail">
              <Poster title={selected.title} url={selected.poster} />
              <div>
                <h2>{selected.title}</h2>
                <p>{selected.original_title}</p>
                <Badge>{selected.year}</Badge>
              </div>
            </div>
            <p className="overview">
              {selected.overview ||
                "暂无简介"}
            </p>
            <Field label="入库类型">
              <select
                value={selected.kind}
                onChange={(e) =>
                  setSelected({ ...selected, kind: e.target.value })
                }
              >
                <option value="tv">剧集</option>
                <option value="movie">电影</option>
              </select>
            </Field>
            <div className="dialog-footer">
              <Button disabled={busy} onClick={collect}>
                <Plus size={16} />
                {busy ? "正在录入…" : "加入作品库"}
              </Button>
            </div>
          </>
        )}
      </Dialog>
      {importCandidate && <MatchDialog files={[]} initialCandidate={importCandidate} onClose={() => setImportCandidate(null)} onMatched={work => { query.refetch(); onOpen(work.id); }} />}
    </>
  );
}

function WorkOrganization({ work, onClose }: { work: Row; onClose: () => void }) {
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
      queryKey: ["files", "review", status, page],
      queryFn: ({ signal }) => api<WorkPage | Row[]>(`/files?review=true&status=${status}&page=${page}`, { signal }),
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
