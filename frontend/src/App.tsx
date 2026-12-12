import { lazy, Suspense, useEffect, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";
import { NavLink, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertCircle,
  ArrowRight,
  Bell,
  CheckCircle2,
  Clapperboard,
  Compass,
  Download,
  FolderSync,
  History,
  Library,
  LogOut,
  Menu,
  Settings,
  X,
} from "lucide-react";
import { api, post } from "./api";
import { Button } from "./components/ui/button";
import {
  ErrorState,
  Field,
  Loading,
  NoticeContext,
} from "./components/shared";
import {
  LibraryPage,
  DiscoveryPage,
  OrganizePage,
  WorkDetail,
} from "./pages/Media";
import { DownloadsPage, SubscriptionsPage } from "./pages/Activity";
import { SettingsPage } from "./pages/Settings";
import { UpscalePage } from "./components/upscale";
import { WatchHistoryPage } from "./pages/WatchHistory";
import { CinemaRedirect } from "./pages/Cinema";

const PlaybackPage = lazy(() => import("./components/online-playback"));

import { AttentionPage } from "./pages/Attention";
const navigation = [
  { path: "/", label: "媒体库", en: "LIBRARY", icon: Library },
  { path: "/discover", label: "发现", en: "DISCOVER", icon: Compass },
  { path: "/history", label: "观看记录", en: "HISTORY", icon: History },
  { path: "/subscriptions", label: "追番", en: "FOLLOWING", icon: Bell },
  { path: "/organize", label: "整理", en: "ORGANIZE", icon: FolderSync },
  { path: "/downloads", label: "下载", en: "DOWNLOADS", icon: Download },
  { path: "/attention", label: "异常处理", en: "ATTENTION", icon: AlertCircle },
  { path: "/upscale", label: "超分", en: "UPSCALE", icon: Clapperboard },
];
function Auth({
  initialized,
  onDone,
}: {
  initialized: boolean;
  onDone: () => void;
}) {
  const [username, setUsername] = useState("admin"),
    [password, setPassword] = useState(""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      await post(initialized ? "/auth/login" : "/auth/setup", {
        username,
        password,
      });
      onDone();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="auth-page">
      <div className="auth-story">
        <div className="brand">
          <span className="brand-mark">
            <img src="/anitrack-icon.png" alt="" />
          </span>
          <strong>AniTrack</strong>
        </div>
        <img className="auth-logo" src="/anitrack-logo.png" alt="AniTrack" />
      </div>
      <div className="auth-form">
        <span className="step-kicker">
          {initialized ? "WELCOME BACK" : "01 / 开始设置"}
        </span>
        <h2>{initialized ? "欢迎回来" : "给你的媒体库安个家"}</h2>
        <p>
          {initialized
            ? "登录后，继续收好你喜欢的故事。"
            : "先创建管理员账号，随后连接媒体目录与下载器。"}
        </p>
        <form onSubmit={submit}>
          <Field label="管理员账号">
            <input
              autoComplete="username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              required
            />
          </Field>
          <Field label="密码">
            <input
              autoComplete={initialized ? "current-password" : "new-password"}
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </Field>
          {error && (
            <div className="form-error" role="alert">
              {error}
            </div>
          )}
          <Button disabled={busy} type="submit">
            {busy ? "正在处理…" : initialized ? "登录" : "创建账号并继续"}
            <ArrowRight size={17} />
          </Button>
        </form>
        <small>配置与媒体均保存在你的设备上。</small>
      </div>
    </main>
  );
}

export default function App() {
  const location = useLocation(), watching = location.pathname === "/watch";
  const client = useQueryClient(),
    navigate = useNavigate(),
    auth = useQuery({
      queryKey: ["auth"],
      queryFn: ({ signal }) => api("/auth/status", { signal }),
      retry: false,
    });
  const [toast, setToast] = useState<{ text: string; error?: boolean } | null>(
      null,
    ),
    [mobile, setMobile] = useState(false),
    [selected, setSelected] = useState<{ id: string; season?: number; complete?:boolean } | null>(null);
  const openWork = (id: string, season?: number, complete?:boolean) => setSelected({ id, season, complete });
  const summary = useQuery({
    queryKey: ["summary"],
    queryFn: ({ signal }) => api("/summary", { signal }),
    enabled: !!auth.data?.authenticated && !watching,
    refetchInterval: 30000,
  });
  useEffect(() => {
    const fn = () => client.invalidateQueries({ queryKey: ["auth"] });
    window.addEventListener("auth-expired", fn);
    return () => window.removeEventListener("auth-expired", fn);
  }, [client]);
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(null), 6000);
    return () => clearTimeout(timer);
  }, [toast]);
  if (auth.isLoading) return <Loading />;
  if (auth.error)
    return <ErrorState error={auth.error} retry={() => auth.refetch()} />;
  if (!auth.data?.authenticated)
    return (
      <Auth
        initialized={auth.data?.initialized}
        onDone={() => {
          client.invalidateQueries();
          if (!auth.data.initialized) navigate("/settings");
        }}
      />
    );
  return (
    <NoticeContext.Provider value={(text, error) => setToast({ text, error })}>
      <div className={watching ? "watch-shell" : "app-shell"}>
        {watching ? <Suspense fallback={<div className="watch-loading"><Loading /></div>}><PlaybackPage key={location.search} /></Suspense> : <>
        <div
          className={`sidebar-backdrop ${mobile ? "visible" : ""}`}
          onClick={() => setMobile(false)}
        />
        <aside className={`sidebar ${mobile ? "open" : ""}`}>
          <NavLink to="/" className="brand" onClick={() => setMobile(false)}>
            <span className="brand-mark">
              <img src="/anitrack-icon.png" alt="" />
            </span>
            <strong>AniTrack</strong>
          </NavLink>
          <nav>
            {navigation.map(({ path, label, icon: Icon }) => (
              <NavLink
                key={path}
                to={path}
                end={path === "/"}
                onClick={() => setMobile(false)}
                className={({ isActive }) =>
                  isActive ? "nav-link active" : "nav-link"
                }
              >
                <Icon size={20} />
                <span>{label}</span>
                {path === "/organize" && summary.data?.pending > 0 && (
                  <b>{summary.data.pending}</b>
                )}
                {path === "/downloads" && summary.data?.downloads > 0 && (
                  <b>{summary.data.downloads}</b>
                )}
              </NavLink>
            ))}
          </nav>
          <div className="sidebar-bottom">
            <NavLink
              to="/settings"
              onClick={() => setMobile(false)}
              className={({ isActive }) =>
                `nav-link ${isActive ? "active" : ""}`
              }
            >
              <Settings size={20} />
              <span>设置</span>
            </NavLink>
            <div className="sidebar-footer">
              <span>AniTrack v{auth.data.version}</span>
              {!auth.data.desktop && <button
                aria-label="退出登录"
                onClick={async () => {
                  await post("/auth/logout");
                  client.clear();
                  window.location.reload();
                }}
              >
                <LogOut size={15} />
              </button>}
            </div>
          </div>
        </aside>
        <div className="app-main">
          <header className="topbar">
            <Button
              variant="ghost"
              size="icon"
              className="mobile-menu"
              aria-label="打开导航"
              onClick={() => setMobile(true)}
            >
              <Menu size={21} />
            </Button>
          </header>
          <main className="content">
            <Routes>
              <Route path="/" element={<LibraryPage onOpen={openWork} />} />
              <Route
                path="/discover"
                element={<DiscoveryPage onOpen={openWork} />}
              />
              <Route path="/organize" element={<OrganizePage />} />
              <Route path="/discover/search" element={<DiscoveryPage onOpen={openWork} />} />
              <Route
                path="/subscriptions"
                element={<SubscriptionsPage onOpen={openWork} />}
              />
              <Route path="/downloads" element={<DownloadsPage />} />
              <Route path="/attention" element={<AttentionPage />} />
              <Route path="/history" element={<WatchHistoryPage />} />
              <Route path="/cinema" element={<CinemaRedirect />} />
              <Route path="/upscale" element={<UpscalePage />} />
              <Route path="/settings" element={<SettingsPage />} />
              <Route path="*" element={<LibraryPage onOpen={openWork} />} />
            </Routes>
          </main>
        </div>
        {selected && (
          <WorkDetail key={`${selected.id}:${selected.season ?? ""}`} id={selected.id} initialSeason={selected.season} complete={selected.complete} onClose={() => setSelected(null)} />
        )}{" "}
        </>}
        {createPortal(
          <div aria-live="polite" aria-atomic="true">
            {toast && (
              <div
                className={`toast ${toast.error ? "toast-error" : ""}`}
                role={toast.error ? "alert" : "status"}
              >
                <CheckCircle2 size={18} />
                {toast.text}
                <button aria-label="关闭提示" onClick={() => setToast(null)}>
                  <X size={16} />
                </button>
              </div>
            )}
          </div>,
          document.body,
        )}
      </div>
    </NoticeContext.Provider>
  );
}
