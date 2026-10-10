import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowDownToLine,
  ArrowRight,
  BellPlus,
  CalendarDays,
  Check,
  ChevronRight,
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
import { api, post, put, type Row, type Work } from "../api";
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
import { OrganizationGroups } from "../components/organization-groups";
import { Pagination } from "../components/pagination";

import { usePlaybackNavigation } from "../lib/playback";

export function LibraryPage({ onOpen }: { onOpen: (id: string) => void }) {
  const play = usePlaybackNavigation();
  const [params] = useSearchParams(),
    [kind, setKind] = useState(""),
    [status, setStatus] = useState(""),
    [view, setView] = useState("grid"),
    [selected, setSelected] = useState<string[]>([]),
    [plan, setPlan] = useState<Row | null>(null),
    { run, busy } = useAction();
  const q = params.get("q") || "",
    works = useQuery({
      queryKey: ["works", q, kind, status],
      queryFn: () =>
        api<Work[]>(
          `/works?q=${encodeURIComponent(q)}&kind=${kind}&status=${status}`,
        ),
      refetchInterval: 10000,
    });
  const { data: libraries = [] } = useQuery({
    queryKey: ["libraries"],
    queryFn: () => api<Row[]>("/libraries"),
  });
  const [libraryPicker, setLibraryPicker] = useState(false);
  const items = works.data || [];
  async function scan(id: string) {
    await run(
      () => post(`/libraries/${id}/scan`),
      "扫描任务已开始，可在右上角查看进度",
    );
    setLibraryPicker(false);
  }
  async function preview() {
    const result = await run(async () => {
      const files = await api<Row[]>("/files");
      return post("/organization/preview", {
        file_ids: files
          .filter((f) => selected.includes(f.work_id) && f.state !== "missing")
          .map((f) => f.id),
      });
    }, "");
    if (result) setPlan(result);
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
                libraries.length === 1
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
      <section className="library-banner">
        <div>
          <span className="banner-kicker">
            <span />
            让收藏，井井有条
          </span>
          <h2>
            把喜欢的故事，
            <br className="small-only" />
            好好收起来。
          </h2>
          <p>自动整理每一集，留更多时间给下一部好作品。</p>
          <Link to="/discover">
            去发现新故事
            <ArrowRight size={16} />
          </Link>
        </div>
        <div className="banner-visual" aria-hidden="true">
          <div className="visual-orbit" />
          <div className="visual-card card-one">
            <i />
            <b>01</b>
            <span>STORIES</span>
          </div>
          <div className="visual-card card-two">
            <i />
            <b>02</b>
            <span>TO KEEP</span>
          </div>
          <div className="visual-spark">✦</div>
        </div>
      </section>
      <div className="section-toolbar">
        <div className="tabs">
          <button className={!kind ? "active" : ""} onClick={() => setKind("")}>
            全部作品 <span>{items.length}</span>
          </button>
          <button
            className={kind === "tv" ? "active" : ""}
            onClick={() => setKind("tv")}
          >
            剧集
          </button>
          <button
            className={kind === "movie" ? "active" : ""}
            onClick={() => setKind("movie")}
          >
            电影
          </button>
        </div>
        <div className="toolbar-actions">
          <select
            aria-label="媒体状态"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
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
      {selected.length > 0 && (
        <div className="selection-bar">
          <CheckBox
            label={`已选择 ${selected.length} 部作品`}
            checked
            onChange={() => setSelected([])}
          />
          <Button size="sm" onClick={preview}>
            预览整理
          </Button>
        </div>
      )}
      {works.isLoading ? (
        <Loading />
      ) : works.error ? (
        <ErrorState error={works.error} retry={() => works.refetch()} />
      ) : !items.length ? (
        <Empty
          title={
            q || status || kind
              ? "没有符合条件的作品"
              : "你的媒体库，等待第一个故事"
          }
          description={
            q || status || kind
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
              <label className="card-select" aria-label={`选择 ${work.title}`}>
                <input
                  type="checkbox"
                  checked={selected.includes(work.id)}
                  onChange={(e) =>
                    setSelected(
                      e.target.checked
                        ? [...selected, work.id]
                        : selected.filter((id) => id !== work.id),
                    )
                  }
                />
              </label>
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
      {plan && (
        <OrganizationPreview plan={plan} onClose={() => setPlan(null)} />
      )}
    </>
  );
}

import { WorkUpscale } from "../components/upscale";

export function WorkDetail({
  id,
  onClose,
}: {
  id: string;
  onClose: () => void;
}) {
  const play = usePlaybackNavigation();
  const query = useQuery({
      queryKey: ["work", id],
      queryFn: () => api<Row>(`/works/${id}`),
      refetchInterval: 10000,
    }),
    work = query.data;
  const [tab, setTab] = useState("episodes"),
    [season, setSeason] = useState<number | null>(null),
    [match, setMatch] = useState(false),
    [upscale, setUpscale] = useState(false),
    [organize, setOrganize] = useState(false),
    [filePage, setFilePage] = useState(1),
    [resources, setResources] = useState(false),
    [follow, setFollow] = useState(false),
    [followSettings, setFollowSettings] = useState<Row | null>(null),
    [edit, setEdit] = useState(false),
    [draft, setDraft] = useState<Row>({}),
    [mappings, setMappings] = useState("[]"),
    { run, busy } = useAction();
  if (!work)
    return (
      <Dialog title="作品详情" open onClose={onClose} wide>
        {query.error ? <ErrorState error={query.error} /> : <Loading />}
      </Dialog>
    );
  const seasons = [
      ...new Set<number>(work.episodes.map((e: Row) => e.season)),
    ].sort((a, b) => a - b),
    currentSeason = season ?? seasons.find((s) => s > 0) ?? 1;
  const following = work.subscriptions?.find((s: Row) => s.kind === "kazumi" && s.season === currentSeason && s.enabled);
  async function toggleFollow() {
    if (following) { const result = await run(() => post(`/subscriptions/${following.id}/cancel`), "已取消追番"); if (result) setTab("episodes"); return; }
    const saved = work?.website_bindings?.[String(currentSeason)];
    if (!saved) { setFollow(true); return; }
    const { work_id, library_id, season, ...binding } = saved;
    const result = await run(() => post("/subscriptions", { kind: "kazumi", work_id, library_id, season, binding, schedule_kind: "daily" }), "已追番");
    if (!result) setFollow(true);
  }
  return (
    <>
      <Dialog title="作品详情" open onClose={onClose} wide>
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
            <div className="id-pills">
              {Object.entries(work.external_ids).map(([key, value]) => (
                <Badge key={key}>
                  {key.toUpperCase()} {String(value)}
                </Badge>
              ))}
            </div>
            <div className="detail-actions">
              <Button variant="outline" onClick={() => play(work)}><Play size={16} />播放</Button>
              <Button onClick={() => setResources(true)}>
                <ArrowDownToLine size={16} />
                补全资源
              </Button>
              {!work.airing?.[String(currentSeason)]?.ended && <Button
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
            文件 <span>{work.files.length}</span>
          </button>
          <button
            className={tab === "metadata" ? "active" : ""}
            onClick={() => setTab("metadata")}
          >
            元数据
          </button>
          {following && <button className={tab === "follow" ? "active" : ""} onClick={() => setTab("follow")}>追番设置</button>}
        </div>
        {tab === "follow" && following && <div className="detail-actions"><span>第 {currentSeason} 季 · {following.last_result}</span><Button variant="outline" onClick={() => setFollowSettings({ ...following, work })}>设置</Button><Button variant="outline" onClick={() => setFollow(true)}>更换来源</Button></div>}
        {tab === "episodes" && (
          <>
            <div className="episode-toolbar">
              <div className="tabs compact">
                {seasons.map((s) => (
                  <button
                    key={s}
                    className={currentSeason === s ? "active" : ""}
                    onClick={() => setSeason(s)}
                  >
                    {s === 0 ? "特别篇" : `第 ${s} 季`}
                  </button>
                ))}
              </div>
              <div className="legend">
                <span className="collected">已收录</span>
                <span className="missing">缺失</span>
                <span className="downloading">下载中</span>
                <span>未播出</span>
              </div>
            </div>
            {work.episodes.length ? (
              <div className="episode-grid">
                {work.episodes
                  .filter((e: Row) => e.season === currentSeason)
                  .map((e: Row) => (
                    <button
                      key={e.id}
                      className={`episode episode-${e.state}`}
                      onClick={() =>
                        e.state === "missing" && setResources(true)
                      }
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
                  work.kind === "movie" ? "电影收录信息" : "暂无分集"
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
        {tab === "files" && (
          <div className="table-wrap">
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
                {work.files.slice((filePage - 1) * 20, filePage * 20).map((f: Row) => (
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
            <Pagination page={filePage} total={work.files.length} onChange={setFilePage} />
          </div>
        )}
        {tab === "metadata" && (
          <div className="metadata-content">
            <div className="section-title"><span>来源：{work.metadata_source?.provider === "tmdb" ? "TMDB" : work.metadata_source?.provider === "bangumi" ? "Bangumi" : "未匹配"}
              {work.metadata_refresh?.updated_at && <small> · {new Date(work.metadata_refresh.updated_at).toLocaleString()}</small>}</span>
              <Button variant="outline" disabled={busy || !work.metadata_source?.provider} onClick={() => run(() => post(`/works/${id}/refresh`), "已开始更新")}>更新</Button></div>
            {work.metadata_refresh?.error && <p className="form-error">{work.metadata_refresh.error}</p>}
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
      {resources && (
        <ResourceBrowser work={work} onClose={() => setResources(false)} onSubmitted={onClose} />
      )}{" "}
      {follow && (
        <ResourceBrowser work={{ ...work, metadata_source: { ...work.metadata_source, season: currentSeason } }} mode="follow" onClose={() => setFollow(false)} />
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
            {["tmdb", "bangumi", "tvdb", "imdb"].map((provider) => (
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

export function DiscoveryPage({ onOpen }: { onOpen: (id: string) => void }) {
  const play = usePlaybackNavigation();
  const loadMore = useRef<HTMLDivElement>(null);
  const [mode, setMode] = useState("trending"),
    [q, setQ] = useState(""),
    [search, setSearch] = useState(""),
    [day, setDay] = useState(() => new Date().getDay() || 7),
    [tag, setTag] = useState(""),
    [selected, setSelected] = useState<Row | null>(null),
    { run, busy } = useAction();
  const query = useInfiniteQuery({
    queryKey: ["discover", mode, search, day, tag],
    initialPageParam: 0,
    getNextPageParam: (last: Row[], pages: Row[][]) => {
      if ((mode === "calendar" && !search) || !last.length) return undefined;
      const previous = new Set(pages.slice(0, -1).flat().map(item => item.external_id));
      return last.some(item => !previous.has(item.external_id)) ? pages.reduce((sum, items) => sum + items.length, 0) : undefined;
    },
    queryFn: ({ pageParam }) =>
      api<Row[]>(
        `/discover?mode=${mode}&q=${encodeURIComponent(search)}&day=${day}&tag=${encodeURIComponent(mode === "trending" ? tag : "")}&offset=${pageParam}`,
      ),
    staleTime: 300000,
  });
  const discoveries = [...new Map((query.data?.pages.flat() || []).map(item => [item.external_id, item])).values()];
  useEffect(() => {
    const target = loadMore.current;
    if (!target || !query.hasNextPage || query.isFetching || query.isFetchNextPageError || selected) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) void query.fetchNextPage({ cancelRefetch: false });
    }, { rootMargin: "200px 0px" });
    observer.observe(target);
    return () => observer.disconnect();
  }, [query.data, query.hasNextPage, query.isFetching, query.isFetchNextPageError, query.fetchNextPage, selected]);
  async function collect() {
    if (!selected) return;
    const work = await run(
      () =>
        post("/metadata/import", {
          provider: "bangumi",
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
        title="发现"
        description=""
      />
      <div className="section-toolbar">
        <div className="tabs">
          <button
            className={mode === "trending" ? "active" : ""}
            onClick={() => {
              setMode("trending");
              setSearch("");
            }}
          >
            <Sparkles size={16} />
            热门推荐
          </button>
          <button
            className={mode === "calendar" ? "active" : ""}
            onClick={() => {
              setMode("calendar");
              setSearch("");
            }}
          >
            <CalendarDays size={16} />
            放送时间表
          </button>
        </div>
        <form
          className="inline-search"
          onSubmit={(e) => {
            e.preventDefault();
            setSearch(q);
          }}
        >
          <Search size={17} />
          <input
            placeholder="发现一部番剧…"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
          <Button size="sm" variant="ghost">
            搜索
          </Button>
        </form>
      </div>
      {mode === "trending" && <div className="discovery-categories"><div className="weekday-tabs">{["", "恋爱", "奇幻", "战斗", "日常", "搞笑", "科幻", "悬疑", "冒险", "运动", "音乐", "治愈"].map(value => <button key={value} className={tag === value ? "active" : ""} onClick={() => setTag(value)}>{value || "全部"}</button>)}</div></div>}
      {mode === "calendar" && !search && (
        <div className="weekday-tabs">
          {["整周", "周一", "周二", "周三", "周四", "周五", "周六", "周日"].map(
            (name, i) => (
              <button
                className={day === i ? "active" : ""}
                key={i}
                onClick={() => setDay(i)}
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
            <article key={item.external_id} className="work-card">
              <div className="poster-actions-wrap">
              <button
                className="work-cover"
                onClick={() =>
                  item.work_id ? onOpen(item.work_id) : setSelected(item)
                }
              >
                <Poster title={item.title} url={item.poster} />
                {item.rating > 0 && (
                  <span className="rating">★ {item.rating.toFixed(1)}</span>
                )}
                {item.work_id && (
                  <span className="cover-label">已加入媒体库</span>
                )}
              </button>
              <div className="poster-actions"><button onClick={() => play(item)}><Play size={14} />播放</button><button onClick={() => item.work_id ? onOpen(item.work_id) : setSelected(item)}>{item.work_id ? "详情" : "录入"}</button></div>
              </div>
              <div className="work-caption">
                <button onClick={() => item.work_id ? onOpen(item.work_id) : setSelected(item)}>
                  <h3>{item.title}</h3>
                </button>
                <p>
                  {item.year || "年份未知"}
                  <span>·</span>Bangumi
                </p>
              </div>
            </article>
          ))}
        </div>
      )}
      {query.hasNextPage && <div ref={loadMore} className="discovery-load-more">
        {query.isFetchingNextPage ? <span role="status">加载中…</span> : query.isFetchNextPageError && <><span>加载失败</span><Button variant="outline" onClick={() => query.fetchNextPage({ cancelRefetch: false })}>重试</Button></>}
      </div>}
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
                加入作品库
              </Button>
            </div>
          </>
        )}
      </Dialog>
    </>
  );
}

function WorkOrganization({ work, onClose }: { work: Row; onClose: () => void }) {
  const [selection, setSelection] = useState<string[]>([]);
  const [library, setLibrary] = useState(work.library_id || "");
  const [plan, setPlan] = useState<Row | null>(null);
  const { run, busy } = useAction();
  const { data: libraries = [] } = useQuery({ queryKey: ["libraries"], queryFn: () => api<Row[]>("/libraries") });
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
    queryFn: () => api<Row>("/settings"),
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
  const client = useQueryClient();
  const [status, setStatus] = useState("pending"),
    [selection, setSelection] = useState<string[]>([]),
    [matching, setMatching] = useState(false),
    [plan, setPlan] = useState<Row | null>(null),
    [target, setTarget] = useState(""),
    [history, setHistory] = useState(false),
    [historyPage, setHistoryPage] = useState(1),
    { run, busy } = useAction();
  const query = useQuery({
      queryKey: ["files", "review", status],
      queryFn: () => api<Row[]>(`/files?review=true&status=${status}`),
      refetchInterval: 5000,
    }),
    plans = useQuery({
      queryKey: ["organization"],
      queryFn: () => api<Row[]>("/organization"),
      refetchInterval: 5000,
    }),
    jobs = useQuery({
      queryKey: ["jobs"],
      queryFn: () => api<Row[]>("/jobs"),
      refetchInterval: 3000,
    }),
    { data: libraries = [] } = useQuery({
      queryKey: ["libraries"],
      queryFn: () => api<Row[]>("/libraries"),
    });
  const files = [...(query.data || [])].sort(
      (a, b) =>
        (a.work_id || a.id).localeCompare(b.work_id || b.id) ||
        a.path.localeCompare(b.path),
    ),
    selected = files.filter((f) => selection.includes(f.id));
  const latestJob = jobs.data?.find((job) =>
    ["organize", "archive"].includes(job.kind),
  );
  useEffect(() => {
    const currentFiles = query.data;
    if (currentFiles)
      setSelection((current) => {
        const visible = current.filter((id) =>
          currentFiles.some((file) => file.id === id),
        );
        return visible.length === current.length ? current : visible;
      });
  }, [query.data]);
  useEffect(() => {
    if (latestJob && ["completed", "failed"].includes(latestJob.state)) {
      client.invalidateQueries({ queryKey: ["files"] });
      client.invalidateQueries({ queryKey: ["organization"] });
      client.invalidateQueries({ queryKey: ["summary"] });
      client.invalidateQueries({ queryKey: ["works"] });
    }
  }, [client, latestJob?.id, latestJob?.state]);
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
          <Button variant="outline" onClick={() => setHistory(!history)}>
            {history ? "返回文件" : "整理记录"}
          </Button>
        }
      />
      {latestJob && latestJob.state !== "completed" && (
        <section
          className="organization-feedback"
          aria-label="最近整理任务"
          role="status"
        >
          <div>
            <strong>
              {latestJob.state === "completed"
                ? "整理已完成"
                : latestJob.state === "failed"
                  ? "整理失败"
                  : latestJob.state === "queued"
                    ? "整理任务排队中"
                    : "正在整理文件…"}
            </strong>
            <p>
              {latestJob.state === "completed"
                ? ""
                : latestJob.message}
            </p>
            {latestJob.result?.warning && (
              <p className="form-error">{latestJob.result.warning}</p>
            )}
            {["queued", "running"].includes(latestJob.state) && (
              <progress
                aria-label="整理进度"
                max={1}
                value={latestJob.progress || 0}
              />
            )}
          </div>
          <div className="setting-actions">
            {latestJob.state === "completed" && (
              <Button variant="outline" size="sm" asChild>
                <Link to="/">查看媒体库</Link>
              </Button>
            )}
            {latestJob.state === "failed" && (
              <Button
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() =>
                  run(
                    () => post(`/jobs/${latestJob.id}/retry`),
                    "整理重试已提交",
                  )
                }
              >
                重试整理
              </Button>
            )}
            <Button variant="ghost" size="sm" onClick={() => setHistory(true)}>
              查看整理记录
            </Button>
          </div>
        </section>
      )}
      {history ? (
        <div className="panel">
          {plans.isLoading ? <Loading /> : plans.error ? <ErrorState error={plans.error} retry={() => plans.refetch()} /> : !plans.data?.length ? <Empty title="暂无整理记录" description="" /> : null}
          {plans.data?.slice((historyPage - 1) * 10, historyPage * 10).map((p) => (
            <button
              className="choice-row"
              key={p.id}
              onClick={() => setPlan(p)}
            >
              <FolderSync size={19} />
              <div>
                <strong>{p.entries.length} 个文件</strong>
                <small>{new Date(p.created_at).toLocaleString("zh-CN")}</small>
              </div>
              <Badge state={p.state} />
            </button>
          ))}
          {!!plans.data && plans.data.length > 10 && <nav className="organization-pagination" aria-label="整理记录分页">
            <Button size="sm" variant="outline" disabled={historyPage === 1} onClick={() => setHistoryPage(historyPage - 1)}>上一页</Button>
            <span>{historyPage} / {Math.ceil(plans.data.length / 10)}</span>
            <Button size="sm" variant="outline" disabled={historyPage * 10 >= plans.data.length} onClick={() => setHistoryPage(historyPage + 1)}>下一页</Button>
          </nav>}
        </div>
      ) : (
        <>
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
              ].map(([key, label]) => (
                <button
                  className={status === key ? "active" : ""}
                  key={key}
                  onClick={() => {
                    setStatus(key);
                    setSelection([]);
                  }}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
          {query.isLoading ? (
            <Loading />
          ) : query.error ? (
            <ErrorState error={query.error} />
          ) : !files.length ? (
            <Empty title="暂无待处理文件" description="" />
          ) : (
            <>
              <div className="selection-bar organization-selection">
                <CheckBox
                  checked={!!files.length && selection.length === files.length}
                  indeterminate={
                    selection.length > 0 && selection.length < files.length
                  }
                  onChange={(v) =>
                    setSelection(v ? files.map((f) => f.id) : [])
                  }
                  label={`已选择 ${selection.length} 个文件`}
                />
                <div className="toolbar-actions">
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
                </div>
              </div>
              <OrganizationGroups
                key={status}
                files={files}
                selection={selection}
                onSelect={setSelection}
                onMatch={(ids) => {
                  setSelection(ids);
                  setMatching(true);
                }}
              />
            </>
          )}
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
