import type { Row } from "../api";

export function websiteSources(work?: Row | null): Row[] {
  return work?.website_sources || Object.values(work?.website_bindings || {});
}

export function sourceKey(item?: Row | null): string {
  const source = item?.source || "";
  try {
    const url = new URL(source), id = url.searchParams.get("ids");
    if (id) return JSON.stringify([item?.rule_id, url.host, url.pathname.replace(/\/+$/, ""), id]);
  } catch { /* Non-URL sources use their original identity. */ }
  return JSON.stringify([item?.rule_id, source]);
}

export function sameWebsite(a?: Row | null, b?: Row | null): boolean {
  return !!a && !!b && sourceKey(a) === sourceKey(b);
}

export function websiteSourceLabel(item: Row): string {
  return `${item.season === 0 ? "特别篇" : `第 ${item.season ?? 1} 季`} · ${websiteName(item)}${item.episode_offset ? ` · ${Math.max(1, 1 - item.episode_offset)} → ${Math.max(1, 1 + item.episode_offset)} 集` : ""}`;
}

export function websiteName(item: Row): string {
  if (item.label?.trim()) return item.label.trim();
  if (item.title) return item.title;
  try {
    const url = new URL(item.source), id = url.searchParams.get("ids");
    return `${url.hostname}${id ? ` · ${id}` : ` · ${decodeURIComponent(url.pathname.split("/").filter(Boolean).pop() || "首页")}`}`;
  } catch { return "网站来源"; }
}

export function episodeMappingHint(offset: number): string {
  const first = Math.max(1, 1 - offset);
  return `来源第 ${first} 集 → 本地第 ${first + offset} 集`;
}

export function sourceBindingUrl(source: Row, workId?: string, season?: number): string {
  const query = new URLSearchParams({ rule_id: source.rule_id, source: source.source });
  if (workId) query.set("work_id", workId);
  if (season != null) query.set("season", String(season));
  return `/resources/binding?${query}`;
}
