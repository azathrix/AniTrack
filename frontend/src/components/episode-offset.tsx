import { useEffect, useState } from "react";
import { Button } from "./ui/button";
import { Field } from "./shared";
import { episodeMappingHint } from "../lib/website-sources";

export function EpisodeOffset({ value, onChange, onPendingChange, label = "集数对应" }: {
  value: string; onChange: (value: string) => void; onPendingChange?: (pending: boolean) => void; label?: string;
}) {
  const start = Math.max(1, 1 - Number(value || 0));
  const [source, setSource] = useState(String(start)), [local, setLocal] = useState(String(start + Number(value || 0)));
  useEffect(() => { setSource(String(start)); setLocal(String(start + Number(value || 0))); }, [value, start]);
  const first = Number(source), target = Number(local), offset = target - first;
  const valid = source !== "" && local !== "" && Number.isInteger(first) && Number.isInteger(target)
    && first >= 0 && target >= 0 && first <= 9999 && target <= 9999 && Math.abs(offset) <= 9999;
  useEffect(() => {
    onPendingChange?.(!valid || offset !== Number(value || 0));
    return () => onPendingChange?.(false);
  }, [valid, offset, value, onPendingChange]);
  return <fieldset className="episode-correspondence" aria-label={label}>
    <legend>{label}</legend>
    <div className="episode-correspondence-fields">
      <Field label="来源集号"><input type="number" min="0" max="9999" value={source} onChange={e => setSource(e.target.value)} /></Field>
      <span aria-hidden="true">→</span>
      <Field label="对应本地集号"><input type="number" min="0" max="9999" value={local} onChange={e => setLocal(e.target.value)} /></Field>
      <Button type="button" variant="outline" disabled={!valid || offset === Number(value || 0)} onClick={() => onChange(String(offset))}>应用对应</Button>
    </div>
    <p className="muted">{episodeMappingHint(Number(value || 0))}</p>
    {valid && offset !== Number(value || 0) && <small className="mapping-examples">{[0, 1, 2].map(n => `${first + n} → ${target + n}`).join("　·　")}</small>}
    <details className="mapping-advanced"><summary>高级设置</summary>
      <Field label="集数偏移"><input type="number" min="-9999" max="9999" value={value} onChange={e => onChange(e.target.value)} /></Field>
    </details>
  </fieldset>;
}
