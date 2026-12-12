import { useEffect, useRef } from "react";
import Artplayer from "artplayer";
import Hls from "hls.js";
import { api, ApiError, type Row } from "../api";

// Keep player-specific behavior here so plugins (including danmaku) don't affect source selection.
export function VideoPlayer({ prefs, startAt, onTime, onFinish, url, type, storageKey, contextKey, selection, initialGeneration = 0, onRegistered, onError }: { prefs:{intro:number;outro:number;auto:boolean}; startAt:number; onTime:(time:number)=>void; onFinish?:()=>void; url: string; type: string; storageKey: string; contextKey: string; selection: Row; initialGeneration?: number; onRegistered?: (id: number) => void; onError: (message: string, network?: boolean) => void }) {
  const controls = useRef({prefs,onTime,onFinish,startAt});
  controls.current={prefs,onTime,onFinish,startAt};
  const container = useRef<HTMLDivElement>(null);
  const errorHandler = useRef(onError);
  errorHandler.current = onError;
  const selectionRef = useRef(selection);
  selectionRef.current = selection;
  const registrationHandler = useRef(onRegistered);
  registrationHandler.current = onRegistered;
  const generationRef = useRef(initialGeneration);
  generationRef.current = initialGeneration;
  useEffect(() => {
    if (!container.current) return;
    let hls: Hls | undefined, networkTimer: ReturnType<typeof setTimeout> | undefined;
    let disposed = false, art: Artplayer | undefined, loaded = false, savedAt = 0, sequence = 0;
    let sessionId: number | undefined;
    let expectedSession = generationRef.current, registration: Promise<Row | undefined> | undefined;
    let superseded = false, snapshotReady = false, retryTimer: ReturnType<typeof setTimeout> | undefined, retryDelay = 1000;
    const controller = new AbortController();
    const clientSession = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
    const key = `anitrick:playback:${storageKey}`;
    const selected = selectionRef.current;
    let finished=false;
    const initialTime=controls.current.startAt;
    const save = () => {
      if (!art || !loaded || !Number.isFinite(art.duration) || art.duration <= 0) return;
      const position = art.currentTime, completed = finished || art.video.ended;
      try { if (completed) localStorage.removeItem(key); else localStorage.setItem(key, String(position)); } catch { /* Storage may be disabled. */ }
      if (sessionId) void api("/playback/progress", { method: "POST", keepalive: true, body: JSON.stringify({ context: contextKey,
        media_key: storageKey, position, duration: art.duration, completed, selection: selected,
        client_session: clientSession, session_id: sessionId, sequence: ++sequence }) }).catch(() => { /* Retry on the next update; local progress is retained. */ });
      savedAt = Date.now();
    };
    function register(): Promise<Row | undefined> {
      if (disposed || superseded || sessionId || !snapshotReady) return Promise.resolve(undefined);
      if (registration) return registration;
      clearTimeout(retryTimer);
      registration = api<Row>("/playback/progress/session", { method: "POST",
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]),
        body: JSON.stringify({ context: contextKey, media_key: storageKey, client_session: clientSession, expected_session: expectedSession }),
      }).then(started => {
        if (disposed) return undefined;
        if (started.accepted === false) { superseded = true; return undefined; }
        sessionId = started.session_id;
        registrationHandler.current?.(started.session_id);
        // Once video has started, publish its current position without seeking
        // back to the progress returned by a delayed registration.
        if (loaded) save();
        return started;
      }).catch(error => {
        if (!disposed && error instanceof ApiError && error.status < 500 && ![408, 429].includes(error.status)) {
          superseded = true;
          errorHandler.current(error.message);
          return undefined;
        }
        if (!disposed) {
          retryTimer = setTimeout(() => { void register(); }, retryDelay);
          retryDelay = Math.min(retryDelay * 2, 30000);
        }
        return undefined;
      }).finally(() => { registration = undefined; });
      return registration;
    }
    const reconnect = () => { if (!sessionId) void register(); else save(); };
    const hidden = () => { if (document.visibilityState === "hidden") save(); };
    window.addEventListener("pagehide", save);
    window.addEventListener("online", reconnect);
    document.addEventListener("visibilitychange", hidden);
    async function start() {
      let previous: Row | null = null;
      let serverAvailable = false;
      try {
        const snapshot = await api<Row>(`/playback/progress/state?context=${encodeURIComponent(contextKey)}&media_key=${encodeURIComponent(storageKey)}`,
          { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]) });
        expectedSession = snapshot.generation; previous = snapshot.progress; serverAvailable = true;
      } catch { /* Keep the page's previously observed generation when this read fails. */ }
      snapshotReady = true;
      const started = await register();
      if (started) { previous = started.progress; serverAvailable = true; }
      if (disposed || !container.current) return;
    art = new Artplayer({
      container: container.current, url, type, lang: "zh-cn", theme: "#6065f5",
      autoplay: true, volume: 0.7, setting: true, playbackRate: true,
      fullscreen: true, pip: true, hotkey: true, mutex: true,
      customType: { m3u8(video, source) {
        if (Hls.isSupported()) {
          hls = new Hls({ maxBufferLength: 60, maxMaxBufferLength: 180 });
          let reconnects = 0;
          hls.on(Hls.Events.FRAG_BUFFERED, () => { reconnects = 0; });
          hls.on(Hls.Events.ERROR, (_, data) => {
            if (data.details === Hls.ErrorDetails.BUFFER_STALLED_ERROR && hls) {
              hls.config.maxBufferLength = Math.min(180, hls.config.maxBufferLength + 30);
            }
            if (data.fatal && data.type === Hls.ErrorTypes.NETWORK_ERROR && reconnects < 3) {
              clearTimeout(networkTimer);
              networkTimer = setTimeout(() => {
                if (disposed || !hls) return;
                if (!hls.levels.length) hls.loadSource(source);
                else hls.startLoad(video.currentTime);
              }, 1000 * 2 ** reconnects++);
              return;
            }
            if (data.fatal) { hls?.stopLoad(); errorHandler.current("视频加载失败，请重试或换源。", data.type === Hls.ErrorTypes.NETWORK_ERROR); }
          });
          hls.loadSource(source); hls.attachMedia(video);
        } else if (video.canPlayType("application/vnd.apple.mpegurl")) video.src = source;
        else errorHandler.current("当前浏览器不支持 HLS 播放，请更换浏览器。");
      } },
    });
    art.on("video:loadedmetadata", () => {
      if (!art || loaded) return;
      let time = previous?.completed ? 0 : previous?.position;
      if (time == null) { try { time = serverAvailable ? 0 : Number(localStorage.getItem(key)); } catch { time = 0; } }
      time = initialTime || time || controls.current.prefs.intro;
      try {
        const speed=Number(localStorage.getItem(contextKey+":speed"));
        if(speed>=0.25 && speed<=4) art.playbackRate=speed;
      } catch { /* Browser storage unavailable */ }
      if (time > 0 && time < art.duration - 5) art.currentTime = time;
      loaded = true;
    });
    const finish = () => {
      if (disposed || finished || !loaded) return;
      finished=true;
      save();
      if (controls.current.prefs.auto) controls.current.onFinish?.();
    };
    art.on("video:ratechange",()=>{
      if (loaded && art) try { localStorage.setItem(contextKey+":speed",String(art.video.playbackRate)); } catch { /* Session only */ }
    });
    art.on("video:timeupdate", () => {
      if (!loaded || !art || disposed) return;
      controls.current.onTime(art.currentTime);
      const {outro}=controls.current.prefs;
      if (!finished && outro>0 && art.duration>outro+5 && art.currentTime>=art.duration-outro) {
        art.pause();
        finish();
        if (!controls.current.prefs.auto || !controls.current.onFinish) art.currentTime=art.duration;
      } else if (Date.now() - savedAt > 10000) save();
    });
    art.on("video:play",()=>{finished=false;});
    art.on("video:pause", save);
    art.on("video:seeked", save);
    art.on("video:ended", finish);
    art.on("video:error", () => errorHandler.current(art?.video.error?.code === 3 || art?.video.error?.code === 4
      ? "浏览器无法播放这个视频格式，请换源或使用本地播放器。" : "视频加载失败，请重试或换源。", art?.video.error?.code === 2));
    }
    void start().catch(error => { if (!disposed) errorHandler.current(error.message); });
    return () => { disposed = true; clearTimeout(networkTimer); clearTimeout(retryTimer); controller.abort(); save(); window.removeEventListener("pagehide", save); window.removeEventListener("online", reconnect); document.removeEventListener("visibilitychange", hidden); loaded = false; hls?.destroy(); art?.destroy(false); };
  }, [url, type, storageKey, contextKey]);
  return <div ref={container} className="video-player" aria-label="视频播放器" />;
}
