import { useLayoutEffect } from "react";

export function readDiscoveryState<T>(key: string, fallback: T): T {
  try { return JSON.parse(sessionStorage.getItem(`anitrick:discovery:${key}`) || "null") ?? fallback; }
  catch { return fallback; }
}

export function saveDiscoveryState(key: string, value: unknown) {
  try { sessionStorage.setItem(`anitrick:discovery:${key}`, JSON.stringify(value)); } catch { /* Navigation still works without storage. */ }
}

export function useDiscoveryScroll(key: string, ready: boolean) {
  useLayoutEffect(() => {
    if (!ready) return;
    const url = window.location.href;
    const y = readDiscoveryState(`scroll:${key}`, 0);
    let restoring = true;
    const frame = requestAnimationFrame(() => { window.scrollTo(0, y); restoring = false; });
    // Navigation can shrink the document and emit a final scroll-to-zero event.
    // Capture before the link/button action and ignore events from the next page.
    const save = () => { if (!restoring && window.location.href === url) saveDiscoveryState(`scroll:${key}`, window.scrollY); };
    window.addEventListener("scroll", save, { passive: true });
    window.addEventListener("pagehide", save);
    document.addEventListener("click", save, true);
    document.addEventListener("keydown", save, true);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("scroll", save);
      window.removeEventListener("pagehide", save);
      document.removeEventListener("click", save, true);
      document.removeEventListener("keydown", save, true);
    };
  }, [key, ready]);
}
