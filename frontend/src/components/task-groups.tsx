import { useState, type ReactNode } from "react";
import type { Row } from "../api";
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

export function TaskGroups({ rows, render, selected, onSelection }: { rows: Row[]; render: (row: Row) => ReactNode; selected?: string[]; onSelection?: (ids: string[]) => void }) {
  const [page, setPage] = useState(1);
  const groups = new Map<string, Row[]>();
  rows.forEach(row => { const key = row.work_id || "unmatched"; groups.set(key, [...(groups.get(key) || []), row]); });
  const entries = [...groups.entries()];
  const current = Math.min(page, Math.max(1, Math.ceil(entries.length / 5)));
  return <div className="task-groups">{entries.slice((current - 1) * 5, current * 5).map(([key, items]) => {
    const seasons = new Map<number | null, Row[]>();
    items.forEach(item => { const season = item.season ?? null; seasons.set(season, [...(seasons.get(season) || []), item]); });
    const all = items.every(row => selected?.includes(row.id));
    return <section className="task-work-group" key={key}>
      <div className="section-title"><h3>{items[0].work_title || (key === "unmatched" ? "未匹配" : "作品")}</h3><span>{items.length} 项</span>
        {onSelection && <CheckBox label="全选作品" checked={all} indeterminate={!all && items.some(row => selected?.includes(row.id))} onChange={on => onSelection(on ? [...new Set([...(selected || []), ...items.map(row => row.id)])] : (selected || []).filter(id => !items.some(row => row.id === id)))} />}
      </div>
      {[...seasons.entries()].sort(([a], [b]) => (a ?? -1) - (b ?? -1)).map(([season, tasks]) => <details open key={season ?? "unknown"} className="task-season-group"><summary>{season === null ? "其他任务" : season === 0 ? "特别篇" : `第 ${season} 季`} · {tasks.length} 项</summary><SeasonTasks rows={tasks} render={render} selected={selected} onSelection={onSelection} /></details>)}
    </section>;
  })}<Pagination page={current} total={entries.length} size={5} onChange={setPage} /></div>;
}
