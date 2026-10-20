// Reserve browser connections for API requests and cancel images no longer on screen.
let active = 0;
const waiting = new Set<() => void>();

function drain() {
  for (const start of waiting) {
    if (active >= 2) break;
    waiting.delete(start);
    start();
  }
}

export function fetchPoster(url: string, signal: AbortSignal): Promise<Blob> {
  return new Promise((resolve, reject) => {
    const abort = () => {
      waiting.delete(start);
      signal.removeEventListener("abort", abort);
      reject(signal.reason);
    };
    const start = () => {
      if (signal.aborted) { abort(); return; }
      signal.removeEventListener("abort", abort);
      active++;
      const controller = new AbortController();
      const cancel = () => controller.abort(signal.reason);
      signal.addEventListener("abort", cancel, { once: true });
      const timer = setTimeout(() => controller.abort(), 10000);
      fetch(`/api/v1/image?url=${encodeURIComponent(url)}`, {
        signal: controller.signal, credentials: "same-origin", priority: "low",
      }).then(async response => {
        if (!response.ok) throw new Error("海报加载失败");
        return response.blob();
      }).then(resolve, reject).finally(() => {
        clearTimeout(timer);
        signal.removeEventListener("abort", cancel);
        active--;
        drain();
      });
    };
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) { abort(); return; }
    waiting.add(start);
    drain();
  });
}
