import type { Row } from "../api";
import { bytes } from "../lib/utils";
import { CheckBox } from "./shared";

export function TorrentFiles({ files, selected, onChange }: { files: Row[]; selected: number[]; onChange: (ids: number[]) => void }) {
  const toggle = (ids: number[]) => onChange(ids.every((id) => selected.includes(id))
    ? selected.filter((id) => !ids.includes(id)) : [...new Set([...selected, ...ids])]);
  function branch(items: Row[], depth: number): React.ReactNode {
    const groups = new Map<string, Row[]>(), leaves: Row[] = [];
    for (const item of items) {
      const parts = item.path.split("/");
      if (parts.length <= depth + 1) leaves.push(item);
      else groups.set(parts[depth], [...(groups.get(parts[depth]) || []), item]);
    }
    return <>
      {[...groups].map(([name, children]) => {
        const ids = children.map((f) => f.id), count = ids.filter((id) => selected.includes(id)).length;
        return <details className="torrent-folder" open={depth === 0} key={name}><summary>
          <span onClick={(e) => e.stopPropagation()}><CheckBox label={name} checked={count === ids.length} indeterminate={count > 0 && count < ids.length} onChange={() => toggle(ids)} /></span>
          <small>{children.length} 个文件</small></summary><div>{branch(children, depth + 1)}</div></details>;
      })}
      {leaves.map((file) => <div className="torrent-file" key={file.id}><CheckBox label={file.path.split("/").pop()} ariaLabel={`下载文件 ${file.path}`} checked={selected.includes(file.id)} onChange={() => toggle([file.id])} /><span>{bytes(file.size)}</span></div>)}
    </>;
  }
  return <section className="torrent-preview"><div className="section-title"><CheckBox label="全选种子文件" checked={selected.length === files.length}
    indeterminate={selected.length > 0 && selected.length < files.length} onChange={() => toggle(files.map((f) => f.id))} />
    <span>{selected.length} / {files.length} 个 · {bytes(files.filter((f) => selected.includes(f.id)).reduce((sum, f) => sum + f.size, 0))}</span></div>
    <div className="torrent-tree">{branch(files, 0)}</div></section>;
}
