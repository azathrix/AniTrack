import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ChevronRight, FolderOpen, Grid2X2, List, Plus, Play, RefreshCw } from "lucide-react";
import { api, post, type Row, type Work, type LibraryPageResult } from "../api";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { Empty, ErrorState, Loading, PageHead, Poster, useAction } from "../components/shared";
import { Pagination } from "../components/pagination";
import { LibraryShelf } from "./Attention";
import { usePlaybackNavigation } from "../lib/playback";

export { WorkDetail } from "./WorkDetail";
export { DiscoveryPage } from "./Discovery";
export { OrganizePage, OrganizationPreview } from "./Organization";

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
      {!q && !status && !libraryId && page===1 && <LibraryShelf open={onOpen}/>}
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
