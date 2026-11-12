import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, post, type Row } from "../api";
import { episodeMappingHint, sameWebsite, websiteName, websiteSources } from "../lib/website-sources";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";
import { useAction } from "./shared";
import { ActionMenu } from "./ui/action-menu";

export function WorkSources({ work, season, onChoose, onSettings }: {
  work: Row; season: number; onChoose: (source: Row | undefined, mode: "completion" | "follow") => void; onSettings: (subscription: Row) => void;
}) {
  const [removing, setRemoving] = useState<Row | null>(null);
  const [editing, setEditing] = useState<Row | null>(null), [label, setLabel] = useState("");
  useEffect(() => { setEditing(null); setRemoving(null); }, [work.id, season]);
  const { run, busy } = useAction();
  const { data: libraries = [] } = useQuery({ queryKey: ["libraries"], queryFn: ({ signal }) => api<Row[]>("/libraries", { signal }) });
  const sources = websiteSources(work).filter(item => item.season === season);
  return <section className="work-sources">
    <div className="section-title"><h3>网站来源</h3><Button variant="outline" onClick={() => onChoose(undefined, "completion")}>添加来源</Button></div>
    {!sources.length && <p className="muted">本季尚未保存来源</p>}
    {sources.map((source, index) => {
      const following = work.subscriptions?.find((item: Row) => item.enabled && item.season === season && sameWebsite(item.binding, source));
      const library = libraries.find(item => item.id === source.library_id);
      return <article className="work-source-row" key={`${source.rule_id}:${source.source}:${index}`}>
        <div className="work-source-info">{sameWebsite(editing, source) ? <form className="source-note-editor" onSubmit={async event => {
          event.preventDefault();
          const result = await run(() => api(`/works/${work.id}/website-sources`, { method: "PATCH", body: JSON.stringify({ rule_id: source.rule_id, source: source.source, season, label }) }), "备注已保存");
          if (result) setEditing(null);
        }}><input aria-label="来源备注" autoFocus maxLength={100} value={label} onChange={e => setLabel(e.target.value)} />
          <Button size="sm" disabled={busy}>保存备注</Button><Button type="button" size="sm" variant="ghost" onClick={() => setEditing(null)}>取消</Button>
        </form> : <strong title={source.source}>{websiteName(source)}</strong>}
          <p>{[source.road_name, library?.name, work.kind !== "movie" ? episodeMappingHint(source.episode_offset || 0) : ""].filter(Boolean).join(" · ")}</p>
          {following && <small>{following.last_result}</small>}
        </div>
        <div className="work-source-actions">
          <Button variant="outline" size="sm" onClick={() => onChoose(source, "completion")}>补全</Button>
          {following ? <>
            <Button variant="outline" size="sm" onClick={() => onSettings({ ...following, work })}>追番设置</Button>
          </> : work.kind !== "movie" && !work.airing?.[String(season)]?.ended && <Button variant="outline" size="sm" onClick={() => onChoose(source, "follow")}>追番</Button>}
          <ActionMenu disabled={busy} items={[
            { label: "编辑备注", onSelect: () => { setEditing(source); setLabel(source.label || ""); } },
            ...(following ? [{ label: "取消追番", onSelect: () => { void run(() => post(`/subscriptions/${following.id}/cancel`), "已取消追番"); } }] : []),
            { label: "移除来源", onSelect: () => setRemoving(source) },
          ]} />
        </div>
      </article>;
    })}
    <Dialog title="移除来源" description={removing ? websiteName(removing) : ""} open={!!removing} onClose={() => setRemoving(null)}>
      <p>移除后停止此来源的追番，已下载文件和历史记录保留。</p>
      <div className="dialog-footer"><Button variant="outline" onClick={() => setRemoving(null)}>保留</Button>
        <Button disabled={busy} onClick={async () => {
          const result = await run(() => api(`/works/${work.id}/website-sources`, { method: "DELETE", body: JSON.stringify({ rule_id: removing!.rule_id, source: removing!.source, season }) }), "来源已移除");
          if (result) setRemoving(null);
        }}>移除来源</Button></div>
    </Dialog>
  </section>;
}
