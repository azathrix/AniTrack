import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Download, ExternalLink, Library, RefreshCw, Search } from "lucide-react";
import { api, post } from "../api";
import { Badge, ErrorState, Loading, useAction } from "./shared";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";
import { Pagination } from "./pagination";

interface CatalogEntry {
  id?: string;
  name: string;
  version: string;
  author?: string;
  base_url?: string;
  anti_crawler?: boolean;
  state: "available" | "installed" | "update_available" | "name_conflict";
  installed_version: string | null;
}
interface Catalog {
  entries: CatalogEntry[];
  repository_url: string;
  warning: string;
}

export function RuleCatalog() {
  const [open, setOpen] = useState(false), [kind, setKind] = useState("vod");
  const [query, setQuery] = useState(""), [page, setPage] = useState(1);
  const [installing, setInstalling] = useState("");
  const client = useQueryClient(), { run, busy } = useAction(["rules", "rules-catalog", "cinema-recommendations"]);
  const catalog = useQuery({ queryKey: ["rules-catalog", kind],
    queryFn: ({ signal }) => api<Catalog>(`/rules/catalog?kind=${kind}`, { signal }), enabled: open, retry: false });
  const entries = (catalog.data?.entries || []).filter(entry =>
    `${entry.name} ${entry.author || ""}`.toLowerCase().includes(query.trim().toLowerCase()));
  const currentPage = Math.min(page, Math.max(1, Math.ceil(entries.length / 12)));
  return <>
    <Button size="sm" variant="outline" onClick={() => setOpen(true)}><Library size={16} />规则仓库</Button>
    <Dialog title="规则仓库" open={open} onClose={() => setOpen(false)} wide>
      <div className="form-stack">
        <div className="tabs compact" aria-label="仓库类型">
          {[["vod", "影视"], ["kazumi", "Kazumi"]].map(([value, label]) => <button key={value} className={kind === value ? "active" : ""}
            onClick={() => { setKind(value); setQuery(""); setPage(1); }}>{label}</button>)}
        </div>
        <div className="catalog-toolbar">
          <label className="catalog-search"><Search size={17} /><input aria-label="搜索仓库规则" placeholder="搜索规则" value={query}
            onChange={e => { setQuery(e.target.value); setPage(1); }} /></label>
          {kind === "kazumi" && <Button variant="outline" size="sm" disabled={busy || catalog.isFetching} onClick={() => run(async () => {
            const data = await api<Catalog>("/rules/catalog?refresh=true");
            client.setQueryData(["rules-catalog", "kazumi"], data);
            return data;
          }, "已刷新")}><RefreshCw size={15} />刷新</Button>}
        </div>
        {catalog.isLoading && <Loading />}
        {catalog.error && <ErrorState error={catalog.error} retry={() => catalog.refetch()} />}
        {catalog.data?.warning && <div className="callout" role="status">{catalog.data.warning}</div>}
        {catalog.data && <div className="catalog-caption"><span>{entries.length} 个规则</span>
          {catalog.data.repository_url && <a href={catalog.data.repository_url} target="_blank" rel="noreferrer">官方仓库 <ExternalLink size={13} /></a>}
        </div>}
        <div className="catalog-grid">
          {entries.slice((currentPage - 1) * 12, currentPage * 12).map(entry => <article className="catalog-card" key={entry.id || entry.name}>
            <div className="catalog-card-heading"><h3>{entry.name}</h3><Badge>v{entry.version || "1"}</Badge></div>
            <p className="muted">{entry.base_url || entry.author || "Kazumi 社区"}</p>
            {entry.state === "name_conflict" && <p className="catalog-note">已有同名自定义规则，请先编辑或改名。</p>}
            {entry.anti_crawler && <p className="catalog-note">可能需要浏览器解析。</p>}
            <Button size="sm" variant={entry.state === "installed" ? "ghost" : "outline"}
              disabled={busy || entry.state === "installed" || entry.state === "name_conflict"}
              onClick={async () => {
                setInstalling(entry.name);
                await run(() => post("/rules/catalog/install", { kind, id: entry.id, name: entry.name }), "已安装");
                setInstalling("");
              }}>
              {entry.state === "installed" ? <Check size={15} /> : <Download size={15} />}
              {installing === entry.name ? "安装中…" : { available: "安装", installed: "已安装", update_available: "更新", name_conflict: "同名规则" }[entry.state]}
            </Button>
          </article>)}
        </div>
        <Pagination page={currentPage} total={entries.length} size={12} onChange={setPage} />
        {!catalog.isLoading && !catalog.error && !entries.length && <p className="settings-empty">暂无规则</p>}
      </div>
    </Dialog>
  </>;
}
