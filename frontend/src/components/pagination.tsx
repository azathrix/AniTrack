import { Button } from "./ui/button";

export function Pagination({ page, total, size = 20, onChange }: { page: number; total: number; size?: number; onChange: (page: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / size));
  if (pages <= 1) return null;
  const current = Math.min(page, pages);
  return <nav className="organization-pagination" aria-label="分页">
    <Button variant="outline" size="sm" disabled={current === 1} onClick={() => onChange(current - 1)}>上一页</Button>
    <span>{current} / {pages} · {total} 项</span>
    <Button variant="outline" size="sm" disabled={current === pages} onClick={() => onChange(current + 1)}>下一页</Button>
  </nav>;
}
