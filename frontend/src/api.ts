import type { components } from "./api.generated";
export type Work = components["schemas"]["WorkView"];
export type LibraryPageResult = components["schemas"]["WorksPage"];
export type Row = Record<string, any>;
export type WorkPage = { items: Row[]; page: number; total_works: number; page_size: number; summary?: Row; groups?: Row[] };
export const pageItems = (value?: WorkPage | Row[]): Row[] => Array.isArray(value) ? value : value?.items || [];
export const workPagination = (value: WorkPage | Row[] | undefined, onChange: (page: number) => void) =>
  value && !Array.isArray(value) ? { ...value, onChange } : undefined;
export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) { super(message); this.status = status; }
}
export async function api<T = any>(
  path: string,
  options: RequestInit & { timeoutMs?: number } = {},
): Promise<T> {
  const { timeoutMs = options.method && options.method !== "GET" ? 180000 : 45000, ...request } = options;
  const controller = new AbortController();
  const abort = () => controller.abort(options.signal?.reason);
  if (options.signal?.aborted) abort();
  else options.signal?.addEventListener("abort", abort, { once: true });
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
  try {
    const res = await fetch(`/api/v1${path}`, {
      priority: "high",
      ...request,
      signal: controller.signal,
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-Anitrick-Request": "1",
        ...options.headers,
      },
    });
    if (!res.ok) {
      const error = await res.json().catch(() => ({ detail: res.statusText }));
      if (res.status === 401) window.dispatchEvent(new Event("auth-expired"));
      throw new ApiError(
        typeof error.detail === "string"
          ? error.detail
          : JSON.stringify(error.detail),
        res.status,
      );
    }
    return (res.status === 204 ? undefined : await res.json()) as T;
  } catch (error) {
    if (timedOut) throw new ApiError(options.method && options.method !== "GET"
      ? "请求超时，请刷新状态后确认操作结果" : "加载超时，请重试", 408);
    throw error;
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener("abort", abort);
  }
}
export const post = <T = any>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: JSON.stringify(body ?? {}) });
export const put = <T = any>(path: string, body: unknown) =>
  api<T>(path, { method: "PUT", body: JSON.stringify(body) });
