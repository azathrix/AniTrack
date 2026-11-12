import { useMemo, useRef, useState } from "react";

type Config = { episode_offset: number; mappings: Record<string, number>; label: string };
type Draft = { base: string; value: Config; saved?: Config };
function fingerprint(value: Config) {
  return JSON.stringify([value.episode_offset, Object.entries(value.mappings).sort(([a], [b]) => a.localeCompare(b)), value.label]);
}

// Drafts live only in this browser tab. A changed saved binding invalidates an old draft.
export function useCompletionDraft(scope: string, initial: Config) {
  const [edits, setEdits] = useState<Record<string, Draft>>({});
  const liveEdits = useRef(edits);
  const base = fingerprint(initial), key = `anitrick:completion-draft:${scope}`;
  const draft = useMemo(() => {
    if (!scope) return;
    if (edits[scope]?.base === base) return edits[scope];
    try {
      const item = JSON.parse(sessionStorage.getItem(key) || "null");
      if (item?.base === base && Number.isInteger(item.value?.episode_offset) && item.value?.mappings
        && Object.values(item.value.mappings).every(number => Number.isInteger(number) && Number(number) >= 0)
        && typeof item.value.label === "string") return item as Draft;
    } catch { /* Storage can be unavailable; in-memory edits still work. */ }
  }, [scope, key, base, edits]);
  const value = draft?.value || initial, saved = draft?.saved || initial;
  const dirty = fingerprint(value) !== fingerprint(saved);
  function persist(next: Config, baseline: Config) {
    try {
      if (fingerprint(next) === fingerprint(baseline)) sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, JSON.stringify({ base: fingerprint(baseline), value: next }));
    } catch { /* Keep the current dialog usable when storage is full. */ }
  }
  function store(next: Config) {
    if (!scope) return;
    liveEdits.current = { ...liveEdits.current, [scope]: { base, value: next, saved: draft?.saved } };
    setEdits(liveEdits.current);
    persist(next, saved);
  }
  function markSaved() {
    if (!scope) return;
    // A save response may arrive after the user has continued editing.
    const latest = liveEdits.current[scope];
    const next = latest?.base === base ? latest.value : value;
    liveEdits.current = { ...liveEdits.current, [scope]: { base, value: next, saved: value } };
    setEdits(liveEdits.current);
    persist(next, value);
  }
  return { value, dirty, update: (patch: Partial<Config>) => store({ ...value, ...patch }),
    reset: () => store(saved), markSaved };
}
