import { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import type { Row } from "../api";
import { Badge, CheckBox, Poster } from "./shared";
import { Button } from "./ui/button";
import { bytes } from "../lib/utils";

export function OrganizationGroups({
  files,
  selection,
  onSelect,
  onMatch,
}: {
  files: Row[];
  selection: string[];
  onSelect: (ids: string[]) => void;
  onMatch?: (ids: string[]) => void;
}) {
  const [closedWorks, setClosedWorks] = useState<Set<string>>(new Set());
  const [openSeasons, setOpenSeasons] = useState<Record<string, boolean>>({});
  const [pages, setPages] = useState<Record<string, number>>({});
  const [workPage, setWorkPage] = useState(1);
  const chosen = new Set(selection);
  const grouped = new Map<string, Row[]>();
  for (const file of files) {
    const key = file.work_id || file.parsed?.folder_key || file.id;
    grouped.set(key, [...(grouped.get(key) || []), file]);
  }
  function toggle(rows: Row[], selected: boolean) {
    const next = new Set(selection);
    rows.forEach((file) =>
      selected ? next.add(file.id) : next.delete(file.id),
    );
    onSelect([...next]);
  }
  function selector(rows: Row[], label: string, visible: string) {
    const count = rows.filter((file) => chosen.has(file.id)).length;
    return (
      <CheckBox
        label={visible}
        ariaLabel={label}
        checked={count === rows.length}
        indeterminate={count > 0 && count < rows.length}
        onChange={(value) => toggle(rows, value)}
      />
    );
  }
  const works = [...grouped.entries()].sort((a, b) =>
    a[1][0].work_title.localeCompare(b[1][0].work_title, "zh-CN"));
  const workPages = Math.max(1, Math.ceil(works.length / 5));
  const currentWorkPage = Math.min(workPage, workPages);
  return (
    <div className="organization-groups">
      {works.slice((currentWorkPage - 1) * 5, currentWorkPage * 5)
        .map(([key, rows]) => {
          const first = rows[0],
            title = first.work_title;
          const seasons = new Map<string, Row[]>();
          for (const row of rows) {
            const season =
              row.kind === "movie"
                ? "movie"
                : row.season == null
                  ? "unknown"
                  : String(row.season);
            seasons.set(season, [...(seasons.get(season) || []), row]);
          }
          return (
            <section
              className="organization-work panel"
              key={key}
              aria-label={`作品 ${title}`}
            >
              <header className="organization-work-heading">
                <Poster url={first.work_poster} title={title} />
                <div className="organization-work-info">
                  <h3>
                    {title}
                    {first.work_year ? (
                      <small> ({first.work_year})</small>
                    ) : null}
                  </h3>
                  <p>
                    {first.kind === "movie"
                      ? "电影"
                      : `${seasons.size} 个季集分组`}{" "}
                    · {rows.length} 个待处理文件 · 已选{" "}
                    {rows.filter((file) => chosen.has(file.id)).length} 个
                  </p>
                  {selector(rows, `全选作品 ${title}`, "全选作品")}
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  aria-label={`${closedWorks.has(key) ? "展开" : "收起"}作品 ${title}`}
                  aria-expanded={!closedWorks.has(key)}
                  onClick={() =>
                    setClosedWorks((current) => {
                      const next = new Set(current);
                      if (next.has(key)) next.delete(key);
                      else next.add(key);
                      return next;
                    })
                  }
                >
                  {closedWorks.has(key) ? (
                    <ChevronRight size={18} />
                  ) : (
                    <ChevronDown size={18} />
                  )}
                </Button>
              </header>
              {!closedWorks.has(key) &&
                [...seasons.entries()]
                  .sort(
                    (a, b) =>
                      (a[0] === "unknown" ? Infinity : Number(a[0]) || 0) -
                      (b[0] === "unknown" ? Infinity : Number(b[0]) || 0),
                  )
                  .map(([season, items]) => {
                    const seasonKey = `${key}:${season}`;
                    const label =
                      season === "movie"
                        ? "电影"
                        : season === "unknown"
                          ? "季号待确认"
                          : season === "0"
                            ? "特别篇 · 第 0 季"
                            : `第 ${season} 季`;
                    const expanded =
                      openSeasons[seasonKey] ?? items.length <= 12;
                    const sorted = [...items].sort(
                      (a, b) =>
                        (a.episode ?? Infinity) - (b.episode ?? Infinity) ||
                        a.path.localeCompare(b.path, "zh-CN", {
                          numeric: true,
                        }),
                    );
                    const pageCount = Math.max(1, Math.ceil(sorted.length / 20));
                    const page = Math.min(pages[seasonKey] || 1, pageCount);
                    return (
                      <section
                        className="organization-season"
                        key={seasonKey}
                        aria-label={`${title} · ${label}`}
                      >
                        <div className="organization-season-heading">
                          {selector(items, `全选 ${title} · ${label}`, label)}
                          <span>
                            {items.length} 个文件 · 已选{" "}
                            {items.filter((file) => chosen.has(file.id)).length}{" "}
                            个
                          </span>
                          <Button
                            variant="ghost"
                            size="sm"
                            aria-label={`${expanded ? "收起" : "展开"} ${title} · ${label}`}
                            aria-expanded={expanded}
                            onClick={() =>
                              setOpenSeasons({
                                ...openSeasons,
                                [seasonKey]: !expanded,
                              })
                            }
                          >
                            {expanded ? (
                              <ChevronDown size={15} />
                            ) : (
                              <ChevronRight size={15} />
                            )}
                            {expanded ? "收起文件" : "展开文件"}
                          </Button>
                        </div>
                        {expanded && (
                          <div className="table-wrap">
                            <table>
                              <thead>
                                <tr>
                                  <th />
                                  <th>当前文件</th>
                                  <th>集数</th>
                                  <th>大小</th>
                                  <th>待办原因</th>
                                  <th />
                                </tr>
                              </thead>
                              <tbody>
                                {sorted.slice((page - 1) * 20, page * 20).map((file) => (
                                  <tr key={file.id}>
                                    <td>
                                      <input
                                        type="checkbox"
                                        aria-label={`选择文件 ${file.path.split(/[\\/]/).pop()}`}
                                        checked={chosen.has(file.id)}
                                        onChange={(event) =>
                                          toggle([file], event.target.checked)
                                        }
                                      />
                                    </td>
                                    <td className="file-title">
                                      <strong>
                                        {file.path.split(/[\\/]/).pop()}
                                      </strong>
                                      <small title={file.path}>
                                        {file.path}
                                      </small>
                                      <small className="muted">
                                        {file.attention_reason}
                                      </small>
                                    </td>
                                    <td>
                                      {file.kind === "movie"
                                        ? "电影"
                                        : file.episode == null
                                          ? "集号待确认"
                                          : `E${String(file.episode).padStart(2, "0")}${file.episode_end && file.episode_end !== file.episode ? `–E${String(file.episode_end).padStart(2, "0")}` : ""}`}
                                    </td>
                                    <td>{bytes(file.size)}</td>
                                    <td>
                                      <Badge
                                        state={
                                          file.attention_state || file.state
                                        }
                                      >
                                        {file.attention_state === "matched"
                                          ? "待整理"
                                          : undefined}
                                      </Badge>
                                    </td>
                                    <td>
                                      {onMatch && <Button
                                        variant="ghost"
                                        size="sm"
                                        onClick={() => onMatch([file.id])}
                                      >
                                        匹配
                                      </Button>}
                                    </td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                            {pageCount > 1 && <nav className="organization-pagination" aria-label={`${title} · ${label} 分页`}>
                              <Button size="sm" variant="outline" disabled={page === 1} onClick={() => setPages({ ...pages, [seasonKey]: page - 1 })}>上一页</Button>
                              <span>{page} / {pageCount} · {items.length} 个文件</span>
                              <Button size="sm" variant="outline" disabled={page === pageCount} onClick={() => setPages({ ...pages, [seasonKey]: page + 1 })}>下一页</Button>
                            </nav>}
                          </div>
                        )}
                      </section>
                    );
                  })}
            </section>
          );
        })}
      {workPages > 1 && <nav className="organization-pagination" aria-label="作品分页">
        <Button size="sm" variant="outline" disabled={currentWorkPage === 1} onClick={() => setWorkPage(currentWorkPage - 1)}>上一页</Button>
        <span>{currentWorkPage} / {workPages} · {works.length} 部作品</span>
        <Button size="sm" variant="outline" disabled={currentWorkPage === workPages} onClick={() => setWorkPage(currentWorkPage + 1)}>下一页</Button>
      </nav>}
    </div>
  );
}
