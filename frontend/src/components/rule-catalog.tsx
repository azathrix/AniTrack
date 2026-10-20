import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  Download,
  ExternalLink,
  Library,
  RefreshCw,
  Search,
} from "lucide-react";
import { api, post } from "../api";
import { Badge, ErrorState, Loading, useAction } from "./shared";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";

interface CatalogEntry {
  name: string;
  version: string;
  author: string;
  last_update: number | null;
  anti_crawler: boolean;
  state: "available" | "installed" | "update_available" | "name_conflict";
  installed_version: string | null;
}
interface Catalog {
  entries: CatalogEntry[];
  repository_url: string;
  warning: string;
}

export function RuleCatalog() {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [installing, setInstalling] = useState("");
  const client = useQueryClient();
  const { run, busy } = useAction(["rules", "rules-catalog", "cinema-recommendations"]);
  const catalog = useQuery({
    queryKey: ["rules-catalog"],
    queryFn: ({ signal }) => api<Catalog>("/rules/catalog", { signal }),
    enabled: open,
    retry: false,
  });
  const entries = catalog.data?.entries.filter((entry) =>
    `${entry.name} ${entry.author}`
      .toLowerCase()
      .includes(query.trim().toLowerCase()),
  );
  return (
    <>
      <Button size="sm" variant="outline" onClick={() => setOpen(true)}>
        <Library size={16} />
        规则仓库
      </Button>
      <Dialog
        title="Kazumi 规则仓库"
        description=""
        open={open}
        onClose={() => setOpen(false)}
        wide
      >
        <div className="form-stack">
          <div className="catalog-toolbar">
            <label className="catalog-search">
              <Search size={17} />
              <input
                aria-label="搜索仓库规则"
                placeholder="搜索规则名称或作者"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </label>
            <Button
              variant="outline"
              size="sm"
              disabled={busy || catalog.isFetching}
              onClick={() =>
                run(async () => {
                  const data = await api<Catalog>(
                    "/rules/catalog?refresh=true",
                  );
                  client.setQueryData(["rules-catalog"], data);
                  return data;
                }, "规则列表已刷新")
              }
            >
              <RefreshCw size={15} />
              刷新列表
            </Button>
          </div>
          {catalog.isLoading && <Loading />}
          {catalog.error && (
            <ErrorState error={catalog.error} retry={() => catalog.refetch()} />
          )}
          {catalog.data?.warning && (
            <div className="callout" role="status">
              {catalog.data.warning}
            </div>
          )}
          {catalog.data && (
            <div className="catalog-caption">
              <span>{catalog.data.entries.length} 个来源 · 按需安装</span>
              <a
                href={catalog.data.repository_url}
                target="_blank"
                rel="noreferrer"
              >
                查看官方仓库 <ExternalLink size={13} />
              </a>
            </div>
          )}
          <div className="catalog-grid">
            {entries?.map((entry) => (
              <article className="catalog-card" key={entry.name}>
                <div className="catalog-card-heading">
                  <h3>{entry.name}</h3>
                  <Badge>v{entry.version || "未知"}</Badge>
                </div>
                <p className="muted">
                  {entry.author || "Kazumi 社区"}
                  {entry.last_update
                    ? ` · ${new Date(entry.last_update).toLocaleDateString("zh-CN")}`
                    : ""}
                </p>
                <p className="catalog-note">
                  {entry.state === "name_conflict"
                    ? "已有同名自定义规则，请先编辑或改名。"
                    : entry.anti_crawler
                      ? "含反爬配置，可能需要网页解析服务；自定义验证码脚本暂不支持。"
                      : entry.state === "update_available"
                        ? `已安装 v${entry.installed_version}，有新版本可用。`
                        : "安装后可测试搜索，并随时启用或停用。"}
                </p>
                <Button
                  size="sm"
                  variant={entry.state === "installed" ? "ghost" : "outline"}
                  disabled={
                    busy ||
                    entry.state === "installed" ||
                    entry.state === "name_conflict"
                  }
                  onClick={async () => {
                    setInstalling(entry.name);
                    await run(
                      () =>
                        post("/rules/catalog/install", { name: entry.name }),
                      `${entry.name} 已${entry.state === "update_available" ? "更新" : "安装"}`,
                    );
                    setInstalling("");
                  }}
                >
                  {entry.state === "installed" ? (
                    <Check size={15} />
                  ) : (
                    <Download size={15} />
                  )}
                  {installing === entry.name
                    ? "正在安装…"
                    : {
                        available: "安装",
                        installed: "已安装",
                        update_available: "更新",
                        name_conflict: "同名规则",
                      }[entry.state]}
                </Button>
              </article>
            ))}
          </div>
          {entries?.length === 0 && (
            <p className="settings-empty">
              {query
                ? "没有找到匹配的规则，试试其他关键词。"
                : "仓库暂无可安装规则，可刷新列表或自定义安装。"}
            </p>
          )}
        </div>
      </Dialog>
    </>
  );
}
