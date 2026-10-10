import { useEffect, useRef } from "react";
import Artplayer from "artplayer";
import Hls from "hls.js";

// Keep player-specific behavior here so plugins (including danmaku) don't affect source selection.
export function VideoPlayer({ url, type, storageKey, onError }: { url: string; type: string; storageKey: string; onError: (message: string) => void }) {
  const container = useRef<HTMLDivElement>(null);
  const errorHandler = useRef(onError);
  errorHandler.current = onError;
  useEffect(() => {
    if (!container.current) return;
    let hls: Hls | undefined;
    const art = new Artplayer({
      container: container.current, url, type, lang: "zh-cn", theme: "#6065f5",
      autoplay: true, volume: 0.7, setting: true, playbackRate: true,
      fullscreen: true, pip: true, hotkey: true, mutex: true,
      customType: { m3u8(video, source) {
        if (Hls.isSupported()) {
          hls = new Hls({ maxBufferLength: 30, maxMaxBufferLength: 60 });
          hls.on(Hls.Events.ERROR, (_, data) => {
            if (data.fatal) { hls?.stopLoad(); errorHandler.current("视频加载失败，请重试或换源。"); }
          });
          hls.loadSource(source); hls.attachMedia(video);
        } else if (video.canPlayType("application/vnd.apple.mpegurl")) video.src = source;
        else errorHandler.current("当前浏览器不支持 HLS 播放，请更换浏览器。");
      } },
    });
    const key = `anitrick:playback:${storageKey}`;
    art.on("video:loadedmetadata", () => {
      try { const time = Number(localStorage.getItem(key)); if (time > 0 && time < art.duration - 5) art.currentTime = time; } catch { /* Storage may be disabled. */ }
    });
    let savedAt = 0;
    const save = () => { try { if (art.currentTime > 0) localStorage.setItem(key, String(art.currentTime)); } catch { /* Optional history. */ } };
    art.on("video:timeupdate", () => { if (Date.now() - savedAt > 5000) { save(); savedAt = Date.now(); } });
    art.on("video:ended", () => { try { localStorage.removeItem(key); } catch { /* Optional history. */ } });
    art.on("video:error", () => errorHandler.current(art.video.error?.code === 3 || art.video.error?.code === 4
      ? "浏览器无法播放这个视频格式，请换源或使用本地播放器。" : "视频加载失败，请重试或换源。"));
    return () => { if (!art.video.ended) save(); hls?.destroy(); art.destroy(false); };
  }, [url, type, storageKey]);
  return <div ref={container} className="video-player" aria-label="视频播放器" />;
}
