import {
  cloneElement,
  createContext,
  isValidElement,
  useContext,
  useEffect,
  useRef,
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
import { fetchPoster } from "../lib/poster";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";

export const NoticeContext = createContext<
  (text: string, error?: boolean) => void
>(() => {});
export function useAction(keys: string[] = ["works", "work", "files", "organization", "downloads", "download-detail", "remote-tasks", "subscriptions", "source-picker", "source-binding", "cinema-recommendations", "summary"]) {
  const notify = useContext(NoticeContext),
    client = useQueryClient();
  const [busy, setBusy] = useState(false);
  async function run<T>(
    action: () => Promise<T>,
    message = "已保存",
    affectedKeys = keys,
  ): Promise<T | undefined> {
    setBusy(true);
    try {
      const result = await action();
      // A completed mutation must not wait for slow or unrelated page reads.
      void client.invalidateQueries({ predicate: query => affectedKeys.includes(String(query.queryKey[0])) });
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
export function Loading({ text = "正在加载…" }: { text?: string }) {
  return (
    <div className="loading" role="status">
      <Loader2 className="spin" size={22} />
      {text}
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
  pausing: "暂停中",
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
  const [image, setImage] = useState("");
  const container = useRef<HTMLDivElement>(null);
  useEffect(() => {
    setImage("");
    if (!url || !container.current) return;
    const controller = new AbortController();
    let objectUrl = "";
    const observer = new IntersectionObserver(entries => {
      if (!entries.some(entry => entry.isIntersecting)) return;
      observer.disconnect();
      void fetchPoster(url, controller.signal).then(blob => {
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setImage(objectUrl);
      }).catch(() => { /* The existing title placeholder remains visible. */ });
    }, { rootMargin: "200px" });
    observer.observe(container.current);
    return () => {
      observer.disconnect();
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [url]);
  return (
    <div className={`poster ${className}`} ref={container}>
      {image ? (
        <img src={image} alt={title} decoding="async" onError={() => setImage("")} />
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
  disabled,
  checked,
  onChange,
  label,
  indeterminate = false,
  ariaLabel,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: string;
  disabled?: boolean;
  indeterminate?: boolean;
  ariaLabel?: string;
}) {
  return (
    <label className="check-label">
      <input
        type="checkbox"
        disabled={disabled}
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
    { run, busy } = useAction([]);
  async function load(path = "") {
    if (window.aniTrack) {
      const folder = await run(() => window.aniTrack!.chooseFolder(), "", ["settings"]);
      if (folder) onChange(folder);
      return;
    }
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
          placeholder={window.aniTrack ? "选择本机目录" : "容器内的挂载目录"}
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
