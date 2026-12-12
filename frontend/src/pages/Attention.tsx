import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, post, put, type Row } from "../api";
import {
  Badge,
  Empty,
  ErrorState,
  Loading,
  PageHead,
  useAction,
} from "../components/shared";
import { Button } from "../components/ui/button";
import { Pagination } from "../components/pagination";

type Issue = {
  kind: string;
  title: string;
  reason: string;
  retry: string;
  link: string;
};
export function AttentionPage() {
  const [kind, setKind] = useState("全部"),
    [page, setPage] = useState(1);
  const { run, busy } = useAction(["attention"]);
  const query = useQuery({
    queryKey: ["attention"],
    queryFn: ({ signal }) => api<Issue[]>("/attention", { signal }),
  });
  const items = (query.data || []).filter(
    (i) => kind === "全部" || i.kind === kind,
  );
  const current = Math.min(page, Math.ceil(items.length / 20) || 1);
  return (
    <>
      <PageHead
        title="异常处理"
        actions={
          <Button variant="outline" onClick={() => query.refetch()}>
            刷新
          </Button>
        }
      />
      <div className="tabs">
        {["全部", "下载", "整理", "追番", "超分"].map((k) => (
          <button
            key={k}
            className={kind === k ? "active" : ""}
            onClick={() => {
              setKind(k);
              setPage(1);
            }}
          >
            {k}
          </button>
        ))}
      </div>
      {query.error ? (
        <ErrorState error={query.error} />
      ) : !query.data ? (
        <Loading />
      ) : !items.length ? (
        <Empty title="暂无异常" description="" />
      ) : (
        items.slice((current - 1) * 20, current * 20).map((i, index) => (
          <div key={index} className="resource-row">
            <div>
              <strong>
                {i.kind} · {i.title}
              </strong>
              <small>{i.reason}</small>
            </div>
            {i.retry ? (
              <Button
                disabled={busy}
                onClick={() =>
                  run(() => post(`/artwork/${i.retry}/retry`), "图片已补齐")
                }
              >
                补齐图片
              </Button>
            ) : (
              <Button asChild variant="outline">
                <Link to={i.link}>处理</Link>
              </Button>
            )}
          </div>
        ))
      )}
      <Pagination page={current} total={items.length} onChange={setPage} />
    </>
  );
}

export function LibraryShelf({ open }: { open: (id: string) => void }) {
  const navigate = useNavigate();
  const history = useQuery({
    queryKey: ["watch-history", 1],
    queryFn: ({ signal }) => api<Row>("/playback/history?page=1", { signal }),
  });
  const recent = useQuery({
    queryKey: ["works", "recent"],
    queryFn: ({ signal }) =>
      api<{ title: string; id: string }[]>("/recent", { signal }),
    refetchInterval: 60000,
  });
  const active: Row[] =
    history.data?.items
      ?.filter((x: Row) => !x.completed && x.position > 0)
      .slice(0, 4) || [];
  return (
    <>
      {!!active.length && (
        <div className="library-shelf">
          <strong>继续观看</strong>
          {active.map((x) => (
            <Button
              variant="outline"
              key={x.context}
              onClick={() => {
                const params = new URLSearchParams({
                  context: x.context,
                  title: x.title,
                });
                if (x.work_id) params.set("work", x.work_id);
                else if (x.subject) params.set("subject", x.subject);
                navigate("/watch?" + params, { state: { returnTo: "/" } });
              }}
            >
              {x.title} {x.episode_title}
            </Button>
          ))}
        </div>
      )}
      {!!recent.data?.length && (
        <div className="library-shelf">
          <strong>最近更新</strong>
          {recent.data.map((x) => (
            <Button variant="ghost" key={x.id} onClick={() => open(x.id)}>
              {x.title}
            </Button>
          ))}
        </div>
      )}
    </>
  );
}

export function TrackingDetails({
  item,
  open,
}: {
  item: Row;
  open: (id: string, season?: number, complete?: boolean) => void;
}) {
  const [page, setPage] = useState(1);
  const [expanded, setExpanded] = useState(false);
  const path = "/subscriptions/" + item.id;
  const { data, error, refetch } = useQuery({
    queryKey: ["tracking", item.id, item.last_checked],
    queryFn: ({ signal }) => api<Row>(path + "/diagnostics", { signal }),
    enabled: expanded,
  });
  const { run, busy } = useAction(["tracking"]);
  return (
    <details onToggle={(e) => setExpanded(e.currentTarget.open)}>
      <summary>缺集与备用来源</summary>
      {error ? (
        <ErrorState error={error} retry={() => refetch()} />
      ) : (
        data && (
          <>
            <div className="toolbar-actions">
              {data.episodes.slice((page - 1) * 20, page * 20).map((e: Row) =>
                e.download_id ? (
                  <Link key={e.number} to={"/downloads?task=" + e.download_id}>
                    第 {e.number} 集 <Badge state={e.task_state} />
                  </Link>
                ) : (
                  <span key={e.number}>缺第 {e.number} 集</span>
                ),
              )}
              {!data.episodes.length && "暂无待处理集数"}
            </div>
            <Pagination
              page={page}
              total={data.episodes.length}
              onChange={setPage}
            />
            <Button
              size="sm"
              variant="outline"
              onClick={() => open(item.work_id, item.season, true)}
            >
              补全资源
            </Button>
            <label>
              备用来源
              <select
                value={data.backup}
                disabled={busy}
                onChange={(e) => {
                  const choice = data.choices[Number(e.target.value)] || null;
                  void run(
                    () => put(path + "/backup", choice),
                    "备用来源已保存",
                  );
                }}
              >
                <option value={-1}>关闭</option>
                {data.choices.map((x: Row, i: number) => (
                  <option key={i} value={i}>
                    {x.label || x.source} · {x.road_name || x.road + 1}
                  </option>
                ))}
              </select>
            </label>
          </>
        )
      )}
    </details>
  );
}
