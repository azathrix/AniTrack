import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Play, Trash2 } from "lucide-react";
import { api, post, type Row } from "../api";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { Empty, ErrorState, Loading, PageHead, Poster, useAction } from "../components/shared";
import { Pagination } from "../components/pagination";

function time(seconds: number) {
  const value = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(value / 3600), minutes = Math.floor(value % 3600 / 60), rest = String(value % 60).padStart(2, "0");
  return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${minutes}:${rest}`;
}

export function WatchHistoryPage() {
  const [page, setPage] = useState(1), [clearing, setClearing] = useState(false);
  const navigate = useNavigate(), { run, busy } = useAction(["watch-history"]);
  const query = useQuery({ queryKey: ["watch-history", page], queryFn: ({ signal }) => api<Row>(`/playback/history?page=${page}`, { signal }) });
  async function clear(context?: string) {
    const result = await run(() => post("/playback/history/cleanup", context ? { contexts: [context] } : { all: true }), "已清除");
    if (result) setClearing(false);
  }
  function play(item: Row) {
    const params = new URLSearchParams({ context: item.context, title: item.title });
    if (item.work_id) params.set("work", item.work_id);
    else if (item.subject) params.set("subject", item.subject);
    navigate(`/watch?${params}`, { state: { returnTo: "/history" } });
  }
  return <>
    <PageHead title="观看记录" actions={!!query.data?.total && <Button variant="outline" disabled={busy} onClick={() => setClearing(true)}>清除全部</Button>} />
    {query.isLoading ? <Loading /> : query.error ? <ErrorState error={query.error} retry={() => query.refetch()} /> : !query.data?.items.length ? <Empty title="暂无观看记录" description="" /> : <>
      <div className="watch-history-list">{query.data.items.map((item: Row) => <article key={item.context} className="watch-history-row">
        <Poster url={item.poster} title={item.title} />
        <div className="watch-history-info">
          <h2>{item.title}</h2>
          <p>{item.kind !== "movie" && item.episode_title ? `${item.season === 0 ? "特别篇" : `第 ${item.season} 季`} · ${item.episode_title}` : item.kind === "movie" ? "电影" : "视频"}{item.source && ` · ${item.source}`}</p>
          <progress aria-label={`${item.title} 观看进度`} value={item.position} max={item.duration} />
          <div className="watch-history-meta"><span>{item.completed ? "已看完" : `${time(item.position)} / ${time(item.duration)}`}</span><time dateTime={item.updated_at}>{new Date(item.updated_at).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })}</time></div>
        </div>
        <div className="watch-history-actions"><Button variant="outline" onClick={() => play(item)}><Play size={15} />{item.completed ? "重看" : "继续播放"}</Button><Button variant="ghost" size="icon" aria-label={`清除 ${item.title} 的观看记录`} disabled={busy} onClick={() => clear(item.context)}><Trash2 size={17} /></Button></div>
      </article>)}</div>
      <Pagination page={query.data.page} total={query.data.total} size={query.data.page_size} onChange={setPage} />
    </>}
    <Dialog title="清除观看记录" description="将清除所有观看记录和播放进度，媒体文件保留。" open={clearing} onClose={() => setClearing(false)}>
      <div className="dialog-footer"><Button variant="outline" onClick={() => setClearing(false)}>取消</Button><Button disabled={busy} onClick={() => clear()}>清除</Button></div>
    </Dialog>
  </>;
}
