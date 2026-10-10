import {
  cloneElement,
  createContext,
  isValidElement,
  useContext,
  useId,
  useState,
  type ReactElement,
  type ReactNode,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  AlertCircle,
  Check,
  Film,
  FolderOpen,
  Loader2,
  Search,
  Sparkles,
} from "lucide-react";
import { api, type Row } from "../api";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";

export const NoticeContext = createContext<
  (text: string, error?: boolean) => void
>(() => {});
export function useAction() {
  const notify = useContext(NoticeContext),
    client = useQueryClient();
  const [busy, setBusy] = useState(false);
  async function run<T>(
    action: () => Promise<T>,
    message = "已保存",
  ): Promise<T | undefined> {
    setBusy(true);
    try {
      const result = await action();
      await client.invalidateQueries();
      if (message) notify(message);
      return result;
    } catch (error) {
      notify((error as Error).message, true);
      return undefined;
    } finally {
      setBusy(false);
    }
  }
  return { run, busy, notify };
}
export function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  const hintId = useId();
  const control =
    isValidElement(children) && typeof children.type === "string"
      ? cloneElement(children as ReactElement<Record<string, unknown>>, {
          "aria-label": label,
          "aria-describedby": hint ? hintId : undefined,
        })
      : children;
  return (
    <label className="field">
      <span>{label}</span>
      {control}
      {hint && <small id={hintId}>{hint}</small>}
    </label>
  );
}
export function Empty({
  title,
  description,
  action,
  icon = "library",
}: {
  title: string;
  description: string;
  action?: ReactNode;
  icon?: string;
}) {
  return (
    <div className="empty">
      <div className="empty-art">
        <div className="empty-card rear" />
        <div className="empty-card middle" />
        <div className="empty-card front">
          {icon === "search" ? (
            <Search size={34} />
          ) : icon === "sparkles" ? (
            <Sparkles size={34} />
          ) : (
            <Film size={34} />
          )}
          <i />
          <i />
        </div>
      </div>
      <h3>{title}</h3>
        {description && <p>{description}</p>}
      {action}
    </div>
  );
}
export function Loading() {
  return (
    <div className="loading" role="status">
      <Loader2 className="spin" size={22} />
      正在加载…
    </div>
  );
}
export function ErrorState({
  error,
  retry,
}: {
  error: unknown;
  retry?: () => void;
}) {
  return (
    <div className="error-panel" role="alert">
      <AlertCircle size={20} />
      <div>
        <strong>暂时未能完成</strong>
        <p>{(error as Error)?.message || "请稍后重试"}</p>
      </div>
      {retry && (
        <Button variant="outline" onClick={retry}>
          重试
        </Button>
      )}
    </div>
  );
}
export const stateNames: Record<string, string> = {
  unmatched: "待匹配",
  matched: "已匹配",
  unmapped: "季集待确认",
  organized: "已归档",
  missing: "缺失",
  queued: "排队中",
  resolving: "解析中",
  running: "处理中",
  downloading: "下载中",
  completed: "已完成",
  failed: "失败",
  paused: "已暂停",
  seeding: "做种中",
  archived: "已归档",
  awaiting_match: "待匹配",
  awaiting_approval: "待确认归档",
  awaiting_path: "等待配置目录",
  ready_to_archive: "准备归档",
  cancelled: "已取消",
  collected: "已收录",
  unaired: "未播出",
  unknown: "日期待确认",
  ready: "可执行",
  conflict: "存在冲突",
  preview: "待确认",
  waiting: "等待中",
};
export function Badge({
  state,
  children,
}: {
  state?: string;
  children?: ReactNode;
}) {
  return (
    <span className={`badge badge-${state || "neutral"}`}>
      {children || stateNames[state || ""] || state}
    </span>
  );
}
export function Poster({
  url,
  title,
  className = "",
}: {
  url?: string;
  title: string;
  className?: string;
}) {
  const [failed, setFailed] = useState(false);
  return (
    <div className={`poster ${className}`}>
      {url && !failed ? (
        <img
          src={`/api/v1/image?url=${encodeURIComponent(url)}`}
          alt={title}
          loading="lazy"
          onError={() => setFailed(true)}
        />
      ) : (
        <div className="poster-placeholder">
          <Film size={28} />
          <span>{title.slice(0, 14)}</span>
        </div>
      )}
    </div>
  );
}
export function PageHead({
  eyebrow,
  title,
  description,
  actions,
}: {
  eyebrow?: string;
  title: string;
  description?: string;
  actions?: ReactNode;
}) {
  return (
    <div className="page-head">
      <div>
        {eyebrow && <span className="eyebrow">{eyebrow}</span>}
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      <div className="head-actions">{actions}</div>
    </div>
  );
}
export function CheckBox({
  checked,
  onChange,
  label,
  indeterminate = false,
  ariaLabel,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: string;
  indeterminate?: boolean;
  ariaLabel?: string;
}) {
  return (
    <label className="check-label">
      <input
        type="checkbox"
        checked={checked}
        ref={(node) => {
          if (node) node.indeterminate = indeterminate;
        }}
        aria-label={ariaLabel}
        onChange={(e) => onChange(e.target.checked)}
      />
      {label}
    </label>
  );
}
export function PathInput({
  value,
  onChange,
}: {
  value: string;
  onChange: (v: string) => void;
}) {
  const [open, setOpen] = useState(false),
    [content, setContent] = useState<Row>({ directories: [] }),
    { run, busy } = useAction();
  async function load(path = "") {
    const data = await run(
      () => api(`/paths?path=${encodeURIComponent(path)}`),
      "",
    );
    if (data) {
      setContent(data);
      setOpen(true);
    }
  }
  return (
    <>
      <div className="input-action">
        <input
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder="容器内的挂载目录"
        />
        <Button
          type="button"
          variant="outline"
          onClick={() => load(value)}
          disabled={busy}
          aria-label="浏览目录"
        >
          <FolderOpen size={17} />
        </Button>
      </div>
      <Dialog title="选择目录" open={open} onClose={() => setOpen(false)}>
        <div className="path-current">
          {content.path || "允许访问的挂载目录"}
        </div>
        <div className="path-list">
          {content.path && (
            <Button variant="ghost" onClick={() => load(content.parent || "")}>
              ← 上一级
            </Button>
          )}
          {content.directories?.map((path: string) => (
            <button key={path} onClick={() => load(path)}>
              <FolderOpen size={18} />
              {path}
            </button>
          ))}
        </div>
        <div className="dialog-footer">
          <Button
            disabled={!content.path}
            onClick={() => {
              onChange(content.path);
              setOpen(false);
            }}
          >
            <Check size={16} />
            使用此目录
          </Button>
        </div>
      </Dialog>
    </>
  );
}
