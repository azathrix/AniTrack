import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowDownToLine, ArrowRight, BellPlus, FolderSync, Play, Search, Sparkles } from "lucide-react";
import { api, post, put, type Row } from "../api";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { ActionMenu } from "../components/ui/action-menu";
import { Badge, Empty, ErrorState, Field, Loading, Poster, useAction } from "../components/shared";
import { MatchDialog, ResourceBrowser } from "../components/dialogs";
import { WebsiteSubscriptionForm } from "../components/resource-browser";
import { bytes } from "../lib/utils";
import { websiteSources } from "../lib/website-sources";
import { WorkSources } from "../components/work-sources";
import { Pagination } from "../components/pagination";
import { usePlaybackNavigation } from "../lib/playback";

import { WorkOrganization } from "./Organization";
import { WorkUpscale } from "../components/upscale";

export function WorkDetail({
  id,
  initialSeason,
  complete,
  onClose,
}: {
  id: string;
  initialSeason?: number;
  complete?:boolean;
  onClose: () => void;
}) {
  const play = usePlaybackNavigation();
  const navigate = useNavigate();
  const query = useQuery({
      queryKey: ["work", id],
      queryFn: ({ signal }) => api<Row>(`/works/${id}?compact=true`, { signal }),
      refetchInterval: query => (query.state.data?.updating || query.state.data?.episodes?.some((e: Row) => e.state === "downloading" && !["paused", "awaiting_approval", "awaiting_path"].includes(e.task_state))) ? 5000 : 60000,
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
    [resources, setResources] = useState(!!complete),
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
                      <Badge state={e.state === "downloading" ? e.task_state || e.state : e.state} />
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
