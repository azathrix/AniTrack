import { useRef, useState, type ReactNode } from "react";
import type { Row, WorkPage } from "../api";
import { Pagination } from "./pagination";
import { CheckBox } from "./shared";

function SeasonTasks({ rows, render, selected, onSelection }: { rows: Row[]; render: (row: Row) => ReactNode; selected?: string[]; onSelection?: (ids: string[]) => void }) {
  const [page, setPage] = useState(1);
  const current = Math.min(page, Math.max(1, Math.ceil(rows.length / 20)));
  const all = rows.every(row => selected?.includes(row.id));
  return <>
    {onSelection && <CheckBox label="全选本季" checked={all} indeterminate={!all && rows.some(row => selected?.includes(row.id))} onChange={on => onSelection(on ? [...new Set([...(selected || []), ...rows.map(row => row.id)])] : (selected || []).filter(id => !rows.some(row => row.id === id)))} />}
    {rows.slice((current - 1) * 20, current * 20).map(render)}
    <Pagination page={current} total={rows.length} onChange={setPage} />
  </>;
}

type GroupProps = { rows: Row[]; render: (row: Row) => ReactNode; selected?: string[]; onSelection?: (ids: string[]) => void;
  pagination?: WorkPage & { onChange: (page: number) => void }; onSeasonPage?: (key: string, page: number) => void;
  loadSelection?: (workId: string | null, season?: number | null) => Promise<Row[]> };

function ServerGroups({ rows, render, selected = [], onSelection, pagination, onSeasonPage, loadSelection }: GroupProps) {
  const known = useRef(new Map<string, Row>());
  const selectedRef = useRef(selected);
  selectedRef.current = selected;
  rows.forEach(row => known.current.set(row.id, row));
  for (const id of known.current.keys()) if (!selected.includes(id) && !rows.some(row => row.id === id)) known.current.delete(id);
  const [pending, setPending] = useState<{ workId: string | null; season?: number | null; on: boolean } | null>(null);
  const [error, setError] = useState("");
  const busy = pending !== null;
  function checked(workId: string | null, season: number | null | undefined, fallback: boolean) {
    return pending?.workId === workId && (pending.season === undefined || pending.season === season) ? pending.on : fallback;
  }
  function count(workId: string | null, season?: number | null) {
    return selected.filter(id => { const row = known.current.get(id); return row && (row.work_id ?? null) === workId &&
      (season === undefined || (row.season ?? null) === season); }).length;
  }
  async function selectGroup(on: boolean, workId: string | null, season?: number | null) {
    if (!loadSelection || !onSelection || busy) return;
    setPending({ workId, season, on }); setError("");
    try {
      const items = await loadSelection(workId, season);
      items.forEach(item => known.current.set(item.id, item));
      const ids = new Set(items.map(item => item.id));
      onSelection(on ? [...new Set([...selectedRef.current, ...ids])] : selectedRef.current.filter(id => !ids.has(id)));
    } catch (cause) { setError((cause as Error).message); } finally { setPending(null); }
  }
  return <div className="task-groups" aria-busy={busy}>
    {error && <p role="alert" className="form-error">{error}</p>}
    {pagination!.groups!.map(group => {
      const chosen = count(group.work_id);
      return <section className="task-work-group" key={group.work_id || "unmatched"}>
        <div className="section-title"><h3>{group.work_title || "未匹配"}</h3><span>{group.total} 项</span>
          {onSelection && <CheckBox label="全选作品" disabled={busy} checked={checked(group.work_id, undefined, chosen === group.total)}
            indeterminate={chosen > 0 && chosen < group.total} onChange={on => void selectGroup(on, group.work_id)} />}
        </div>
        {group.seasons.map((season: Row) => {
          const countSelected = count(group.work_id, season.season);
          return <details open key={season.key} className="task-season-group">
            <summary>{season.season === null ? "其他任务" : season.season === 0 ? "特别篇" : `第 ${season.season} 季`} · {season.total} 项</summary>
            {onSelection && <CheckBox label="全选本季" disabled={busy} checked={checked(group.work_id, season.season, countSelected === season.total)}
              indeterminate={countSelected > 0 && countSelected < season.total}
              onChange={on => void selectGroup(on, group.work_id, season.season)} />}
            {rows.filter(row => (row.work_id ?? null) === group.work_id && (row.season ?? null) === season.season).map(render)}
            <Pagination page={season.page} total={season.total} size={season.page_size}
              onChange={page => onSeasonPage?.(season.key, page)} />
          </details>;
        })}
      </section>;
    })}
    <Pagination page={pagination!.page} total={pagination!.total_works} size={pagination!.page_size} onChange={pagination!.onChange} />
  </div>;
}

export function TaskGroups(props: GroupProps) {
  const { rows, render, selected, onSelection, pagination } = props;
  const [page, setPage] = useState(1);
  if (pagination?.groups) return <ServerGroups {...props} />;
  const groups = new Map<string, Row[]>();
  rows.forEach(row => { const key = row.work_id || "unmatched"; groups.set(key, [...(groups.get(key) || []), row]); });
  const entries = [...groups.entries()];
  const current = pagination?.page || Math.min(page, Math.max(1, Math.ceil(entries.length / 5)));
  return <div className="task-groups">{(pagination ? entries : entries.slice((current - 1) * 5, current * 5)).map(([key, items]) => {
    const seasons = new Map<number | null, Row[]>();
    items.forEach(item => { const season = item.season ?? null; seasons.set(season, [...(seasons.get(season) || []), item]); });
    const all = items.every(row => selected?.includes(row.id));
    return <section className="task-work-group" key={key}>
      <div className="section-title"><h3>{items[0].work_title || (key === "unmatched" ? "未匹配" : "作品")}</h3><span>{items.length} 项</span>
        {onSelection && <CheckBox label="全选作品" checked={all} indeterminate={!all && items.some(row => selected?.includes(row.id))} onChange={on => onSelection(on ? [...new Set([...(selected || []), ...items.map(row => row.id)])] : (selected || []).filter(id => !items.some(row => row.id === id)))} />}
      </div>
      {[...seasons.entries()].sort(([a], [b]) => (a ?? -1) - (b ?? -1)).map(([season, tasks]) => <details open key={season ?? "unknown"} className="task-season-group"><summary>{season === null ? "其他任务" : season === 0 ? "特别篇" : `第 ${season} 季`} · {tasks.length} 项</summary><SeasonTasks rows={tasks} render={render} selected={selected} onSelection={onSelection} /></details>)}
    </section>;
  })}<Pagination page={current} total={pagination?.total_works ?? entries.length} size={5} onChange={pagination?.onChange || setPage} /></div>;
}
