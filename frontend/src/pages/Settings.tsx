import { useEffect, useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import {
  ArrowRight,
  Check,
  CheckCircle2,
  Database,
  Download,
  ExternalLink,
  FolderOpen,
  Globe,
  HardDrive,
  Image,
  Link2,
  Plus,
  RefreshCw,
  Rss,
  Save,
  Settings2,
  ShieldCheck,
  SlidersHorizontal,
  Trash2,
} from "lucide-react";
import { api, post, put, type Row } from "../api";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { RuleCatalog } from "../components/rule-catalog";
import { UpscaleSettings } from "../components/upscale";
import {
  Badge,
  CheckBox,
  Empty,
  ErrorState,
  Field,
  Loading,
  PageHead,
  PathInput,
  useAction,
} from "../components/shared";
import { bytes } from "../lib/utils";

const sections = [
  ["libraries", "媒体目录", FolderOpen],
  ["downloaders", "下载器", Download],
  ["metadata", "元数据与 Jellyfin", Image],
  ["sources", "RSS 与规则源", Rss],
  ["naming", "命名与网络", SlidersHorizontal],
  ["system", "系统维护", ShieldCheck],
  ["upscale", "AI 超分", Image],
] as const;
export function SettingsPage() {
  const [params] = useSearchParams(),
    [section, setSection] = useState(params.get("section") || "libraries"),
    [libraryForm, setLibraryForm] = useState<Row | null>(null),
    [downloaderForm, setDownloaderForm] = useState<Row | null>(null),
    [remoteConfig, setRemoteConfig] = useState<{
      id: string;
      values: Row;
    } | null>(null),
    [feedForm, setFeedForm] = useState(false),
    [feed, setFeed] = useState({ name: "", url: "" }),
    [ruleForm, setRuleForm] = useState(false),
    [ruleEditingId, setRuleEditingId] = useState<string | null>(null),
    [ruleSource, setRuleSource] = useState(""),
    [ruleDoc, setRuleDoc] = useState(""),
    [ruleTest, setRuleTest] = useState<Row | null>(null),
    [testQuery, setTestQuery] = useState(""),
    [testResults, setTestResults] = useState<Row[]>([]),
    [providerDraft, setProviderDraft] = useState<Row>({}),
    [naming, setNaming] = useState<Row>({}),
    [network, setNetwork] = useState<Row>({}),
    [storage, setStorage] = useState<Row>({}),
    { run, busy } = useAction();
  const config = useQuery({
      queryKey: ["settings"],
      queryFn: () => api<Row>("/settings"),
    }),
    libraries = useQuery({
      queryKey: ["libraries"],
      queryFn: () => api<Row[]>("/libraries"),
    }),
    downloaders = useQuery({
      queryKey: ["downloaders"],
      queryFn: () => api<Row[]>("/downloaders"),
    }),
    feeds = useQuery({
      queryKey: ["feeds"],
      queryFn: () => api<Row[]>("/feeds"),
    }),
    rules = useQuery({
      queryKey: ["rules"],
      queryFn: () => api<Row[]>("/rules"),
    });
  useEffect(() => {
    if (config.data) {
      setProviderDraft(config.data.providers);
      setNaming(config.data.naming);
      setNetwork(config.data.network);
      setStorage(config.data.storage);
    }
  }, [config.data]);
  async function saveLibrary(e: FormEvent) {
    e.preventDefault();
    if (!libraryForm) return;
    const result = await run(() =>
      libraryForm.id
        ? put(`/libraries/${libraryForm.id}`, libraryForm)
        : post("/libraries", libraryForm),
    );
    if (result) setLibraryForm(null);
  }
  async function saveDownloader(e: FormEvent) {
    e.preventDefault();
    if (!downloaderForm) return;
    const result = await run(() =>
      downloaderForm.id
        ? put(`/downloaders/${downloaderForm.id}`, downloaderForm)
        : post("/downloaders", downloaderForm),
    );
    if (result) setDownloaderForm(null);
  }
  if (config.isLoading) return <Loading />;
  if (config.error) return <ErrorState error={config.error} />;
  return (
    <>
      <PageHead
        title="设置"
        description=""
      />
      {params.get("setup") && (
        <div className="setup-progress">
          <div className="done">
            <CheckCircle2 size={19} />
            <span>账号已创建</span>
          </div>
          <ArrowRight size={16} />
          <button
            className={libraries.data?.length ? "done" : ""}
            onClick={() => setSection("libraries")}
          >
            <FolderOpen size={19} />
            连接媒体目录
          </button>
          <ArrowRight size={16} />
          <button
            className={
              config.data?.providers?.configured?.includes("tmdb_token")
                ? "done"
                : ""
            }
            onClick={() => setSection("metadata")}
          >
            <Image size={19} />
            配置元数据
          </button>
          <ArrowRight size={16} />
          <button
            className={downloaders.data?.length ? "done" : ""}
            onClick={() => setSection("downloaders")}
          >
            <Download size={19} />
            接入下载器
          </button>
        </div>
      )}
      <div className="settings-layout">
        <nav className="settings-nav">
          {sections.map(([key, label, Icon]) => (
            <button
              className={section === key ? "active" : ""}
              key={key}
              onClick={() => setSection(key)}
            >
              <Icon size={18} />
              {label}
            </button>
          ))}
        </nav>
        <div className="settings-content">
          {section === "libraries" && (
            <>
              <section className="settings-panel">
                <div className="section-title">
                  <div>
                    <h2>媒体目录</h2>
                    <p>应用通过容器挂载路径访问文件。</p>
                  </div>
                  <Button
                    size="sm"
                    onClick={() =>
                      setLibraryForm({
                        name: "",
                        path: "",
                        kind: "tv",
                        auto_organize: false,
                        scan_minutes: 60,
                      })
                    }
                  >
                    <Plus size={16} />
                    添加目录
                  </Button>
                </div>
                {libraries.data?.map((l) => (
                  <div className="settings-item" key={l.id}>
                    <span className="item-icon">
                      <FolderOpen size={22} />
                    </span>
                    <div>
                      <strong>
                        {l.name}
                        <Badge>{l.kind === "tv" ? "剧集" : "电影"}</Badge>
                      </strong>
                      <code>{l.path}</code>
                      <small>
                        每 {l.scan_minutes} 分钟扫描 ·{" "}
                        {l.auto_organize
                          ? "已绑定作品自动整理"
                          : "自动匹配入库，仅异常进入整理待办"}
                      </small>
                    </div>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => setLibraryForm(l)}
                    >
                      编辑
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() =>
                        run(() => post(`/libraries/${l.id}/scan`), "扫描已开始")
                      }
                    >
                      扫描
                    </Button>
                  </div>
                ))}
                {!libraries.data?.length && (
                  <div className="settings-empty">
                    <FolderOpen size={30} />
                    <small>
                      允许挂载范围：{config.data?.roots?.join("、")}
                    </small>
                  </div>
                )}
              </section>
              <section className="settings-panel">
                <div className="section-title">
                  <div>
                    <h2>流媒体下载目录</h2>
                  </div>
                </div>
                <Field label="下载目录">
                  <PathInput
                    value={storage.download_path || ""}
                    onChange={(v) =>
                      setStorage({ ...storage, download_path: v })
                    }
                  />
                </Field>
                <Button
                  variant="outline"
                  disabled={busy}
                  onClick={() => run(() => put("/settings/storage", storage))}
                >
                  <Save size={15} />
                  保存目录
                </Button>
              </section>
            </>
          )}
          {section === "downloaders" && (
            <section className="settings-panel">
              <div className="section-title">
                <div>
                  <h2>下载器</h2>
                </div>
                <Button
                  size="sm"
                  onClick={() =>
                    setDownloaderForm({
                      name: "",
                      kind: "qbittorrent",
                      url: "",
                      credentials: {},
                      enabled: true,
                      options: {
                        archive_policy: "immediate",
                        save_path: "",
                        category: "anitrick",
                        path_mappings: [],
                      },
                    })
                  }
                >
                  <Plus size={16} />
                  接入下载器
                </Button>
              </div>
              {downloaders.data?.map((d) => (
                <div className="downloader-setting" key={d.id}>
                  <div className="section-title">
                    <div className="downloader-brand">
                      <span className={`downloader-logo ${d.kind}`}>
                        {d.kind === "qbittorrent"
                          ? "qB"
                          : d.kind === "transmission"
                            ? "Tr"
                            : "a2"}
                      </span>
                      <div>
                        <h3>{d.name}</h3>
                        <small>{d.kind}</small>
                      </div>
                    </div>
                    <Badge
                      state={
                        d.health?.ok
                          ? "collected"
                          : d.health?.error
                            ? "failed"
                            : "neutral"
                      }
                    >
                      {d.health?.ok
                        ? "连接正常"
                        : d.health?.error
                          ? "连接异常"
                          : "待测试"}
                    </Badge>
                  </div>
                  <code>{d.url}</code>
                  <p>
                    {d.options.archive_policy === "seed"
                      ? "做种达标后归档"
                      : "下载完成即归档"}{" "}
                    · {d.options.path_mappings?.length || 0} 条路径映射
                  </p>
                  {d.health?.error && (
                    <p className="form-error">{d.health.error}</p>
                  )}
                  <div className="setting-actions">
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() =>
                        run(
                          () => post(`/downloaders/${d.id}/test`),
                          "连接测试通过",
                        )
                      }
                    >
                      测试连接
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() =>
                        setDownloaderForm({ ...d, credentials: {} })
                      }
                    >
                      连接与归档设置
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={async () => {
                        const values = await run(
                          () => api(`/downloaders/${d.id}/configuration`),
                          "",
                        );
                        if (values) setRemoteConfig({ id: d.id, values });
                      }}
                    >
                      下载器运行设置
                      <ExternalLink size={13} />
                    </Button>
                  </div>
                </div>
              ))}
              {!downloaders.data?.length && (
                <Empty
                  title="让下载器加入进来"
                  description="支持 qBittorrent、Transmission 和 aria2，可接入多个实例。"
                />
              )}
            </section>
          )}
          {section === "metadata" && (
            <section className="settings-panel">
              <div className="section-title">
                <div>
                  <h2>元数据与 Jellyfin</h2>
                </div>
              </div>
              <form
                className="form-stack"
                onSubmit={(e) => {
                  e.preventDefault();
                  run(() => put("/settings/providers", providerDraft));
                }}
              >
                <Field
                  label="TMDB API Read Access Token"
                  hint={
                    config.data?.providers?.configured?.includes("tmdb_token")
                      ? "已配置，留空保留现有值"
                      : "在 TMDB 账号的 API 设置中获取读取令牌"
                  }
                >
                  <input
                    type="password"
                    autoComplete="off"
                    value={providerDraft.tmdb_token || ""}
                    onChange={(e) =>
                      setProviderDraft({
                        ...providerDraft,
                        tmdb_token: e.target.value,
                      })
                    }
                  />
                </Field>
                <a
                  className="text-link"
                  href="https://www.themoviedb.org/settings/api"
                  target="_blank"
                  rel="noreferrer"
                >
                  打开 TMDB API 设置
                  <ExternalLink size={13} />
                </a>
                <Field
                  label="Bangumi Access Token（可选）"
                  hint={
                    config.data?.providers?.configured?.includes(
                      "bangumi_token",
                    )
                      ? "已配置，留空保留"
                      : "公开发现信息无需登录；有令牌时可以填写"
                  }
                >
                  <input
                    type="password"
                    autoComplete="off"
                    value={providerDraft.bangumi_token || ""}
                    onChange={(e) =>
                      setProviderDraft({
                        ...providerDraft,
                        bangumi_token: e.target.value,
                      })
                    }
                  />
                </Field>
                <div className="form-divider" />
                <h3>整理完成后刷新 Jellyfin</h3>
                <Field label="Jellyfin 服务地址">
                  <input
                    type="url"
                    value={providerDraft.jellyfin_url || ""}
                    onChange={(e) =>
                      setProviderDraft({
                        ...providerDraft,
                        jellyfin_url: e.target.value,
                      })
                    }
                    placeholder="http://192.168.1.10:8096"
                  />
                </Field>
                <Field
                  label="Jellyfin API Key"
                  hint={
                    config.data?.providers?.configured?.includes(
                      "jellyfin_token",
                    )
                      ? "已配置，留空保留"
                      : ""
                  }
                >
                  <input
                    type="password"
                    autoComplete="off"
                    value={providerDraft.jellyfin_token || ""}
                    onChange={(e) =>
                      setProviderDraft({
                        ...providerDraft,
                        jellyfin_token: e.target.value,
                      })
                    }
                  />
                </Field>
                <div>
                  <Button disabled={busy}>
                    <Save size={16} />
                    保存配置
                  </Button>
                </div>
              </form>
            </section>
          )}
          {section === "sources" && (
            <>
              <section className="settings-panel">
                <div className="section-title">
                  <div>
                    <h2>RSS 来源</h2>
                  </div>
                  <Button size="sm" onClick={() => setFeedForm(true)}>
                    <Plus size={16} />
                    添加 RSS
                  </Button>
                </div>
                {feeds.data?.map((f) => (
                  <div className="settings-item" key={f.id}>
                    <span className="item-icon">
                      <Rss size={21} />
                    </span>
                    <div>
                      <strong>{f.name}</strong>
                      <small>{f.url}</small>
                      {f.error && (
                        <small className="form-error">{f.error}</small>
                      )}
                    </div>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() =>
                        run(
                          () => put(`/feeds/${f.id}`, { enabled: !f.enabled }),
                          f.enabled ? "RSS 已停用" : "RSS 已启用",
                        )
                      }
                    >
                      {f.enabled ? "停用" : "启用"}
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() =>
                        run(
                          () => post(`/feeds/${f.id}/refresh`),
                          "RSS 更新已提交",
                        )
                      }
                    >
                      更新
                    </Button>
                  </div>
                ))}
                {!feeds.data?.length && (
                  <p className="settings-empty">
                    添加 RSS 订阅地址，开始收集资源。
                  </p>
                )}
              </section>
              <section className="settings-panel">
                <div className="section-title">
                  <div>
                    <h2>Kazumi 规则源</h2>
                  </div>
                  <div className="setting-actions">
                    <RuleCatalog />
                    <Button
                      size="sm"
                      onClick={() => {
                        setRuleEditingId(null);
                        setRuleSource("");
                        setRuleDoc("");
                        setRuleForm(true);
                      }}
                    >
                      <Plus size={16} />
                      自定义安装
                    </Button>
                  </div>
                </div>
                <div className="callout">
                  <Globe size={17} />
                  {config.data?.resolver
                    ? "网页解析服务已配置"
                    : "浏览器解析未启用"}
                </div>
                {rules.error && (
                  <ErrorState
                    error={rules.error}
                    retry={() => rules.refetch()}
                  />
                )}
                {rules.data?.map((r) => (
                  <div className="rule-item" key={r.id}>
                    <div className="section-title">
                      <div>
                        <h3>
                          {r.name}
                          <Badge>v{r.document.version || "1"}</Badge>
                        </h3>
                        <small>{r.document.baseURL}</small>
                      </div>
                      <CheckBox
                        checked={r.enabled}
                        label="启用"
                        onChange={(v) =>
                          run(() => put(`/rules/${r.id}`, { enabled: v }))
                        }
                      />
                    </div>
                    {r.capabilities?.warnings?.map((w: string) => (
                      <p className="muted" key={w}>
                        {w}
                      </p>
                    ))}
                    <div className="setting-actions">
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => {
                          setRuleTest(r);
                          setTestResults([]);
                        }}
                      >
                        测试搜索
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => {
                          setRuleEditingId(r.id);
                          setRuleDoc(JSON.stringify(r.document, null, 2));
                          setRuleSource(r.source_url);
                          setRuleForm(true);
                        }}
                      >
                        编辑规则
                      </Button>
                      {r.source_url && (
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() =>
                            run(
                              () =>
                                post("/rules", { source_url: r.source_url }),
                              "规则已更新",
                            )
                          }
                        >
                          从来源更新
                        </Button>
                      )}
                    </div>
                  </div>
                ))}
                {!rules.data?.length && (
                  <p className="settings-empty">
                    从规则仓库选择来源，或通过文件、JSON、URL 自定义安装。
                  </p>
                )}
              </section>
            </>
          )}
          {section === "naming" && (
            <>
              <section className="settings-panel">
                <div className="section-title">
                  <div>
                    <h2>统一命名</h2>
                  </div>
                </div>
                <div className="form-stack">
                  <Field label="作品目录模板">
                    <input
                      value={naming.folder ?? "{title}{year}{id}"}
                      onChange={(e) =>
                        setNaming({ ...naming, folder: e.target.value })
                      }
                    />
                  </Field>
                  <Field label="剧集文件模板">
                    <input
                      value={
                        naming.tv ?? "{title} - S{season:02d}E{episode:02d}"
                      }
                      onChange={(e) =>
                        setNaming({ ...naming, tv: e.target.value })
                      }
                    />
                  </Field>
                  <Field label="电影文件模板">
                    <input
                      value={naming.movie ?? "{title}{year}"}
                      onChange={(e) =>
                        setNaming({ ...naming, movie: e.target.value })
                      }
                    />
                  </Field>
                  <div className="callout">
                    <code>
                      {
                        "{title} 名称 · {year} 年份括号 · {id} TMDB 标签 · {season} 季 · {episode} 集"
                      }
                    </code>
                  </div>
                  <div>
                    <Button
                      onClick={() => run(() => put("/settings/naming", naming))}
                      disabled={busy}
                    >
                      保存命名规则
                    </Button>
                  </div>
                </div>
              </section>
              <section className="settings-panel">
                <h2>网络代理</h2>
                <p className="muted">
                  元数据、图片、RSS 与规则源请求使用此代理；NAS
                  下载器连接保持直连。
                </p>
                <Field label="HTTP 代理地址">
                  <input
                    value={network.proxy || ""}
                    onChange={(e) =>
                      setNetwork({ ...network, proxy: e.target.value })
                    }
                    placeholder="http://192.168.1.10:7890"
                  />
                </Field>
                <Button
                  variant="outline"
                  onClick={() => run(() => put("/settings/network", network))}
                  disabled={busy}
                >
                  保存代理
                </Button>
              </section>
            </>
          )}
          {section === "upscale" && <UpscaleSettings />}
          {section === "system" && (
            <section className="settings-panel">
              <div className="section-title">
                <div>
                  <h2>系统维护</h2>
                  <p>数据库、配置和缓存存放在持久化配置目录。</p>
                </div>
                <Badge state="collected">v{config.data?.version}</Badge>
              </div>
              <div className="settings-item">
                <span className="item-icon">
                  <Database size={22} />
                </span>
                <div>
                  <strong>数据库快照</strong>
                  <small>保存一致性备份到 /config/backups。</small>
                </div>
                <Button
                  variant="outline"
                  disabled={busy}
                  onClick={() =>
                    run(
                      () => post("/system/backup"),
                      "数据库快照已保存到配置目录",
                    )
                  }
                >
                  创建备份
                </Button>
              </div>
              <div className="callout">
                完整备份请保存整个 /config 目录，其中 secret.key
                用于解密下载器与元数据凭据。升级前会自动创建数据库快照。
              </div>
              <dl className="system-facts">
                <dt>数据库</dt>
                <dd>SQLite · WAL</dd>
                <dt>媒体探测与封装</dt>
                <dd>FFmpeg / ffprobe</dd>
                <dt>网页解析</dt>
                <dd>
                  {config.data?.resolver
                    ? "已配置独立解析服务"
                    : "未启用（可选）"}
                </dd>
                <dt>文件访问范围</dt>
                <dd>{config.data?.roots.join("、")}</dd>
              </dl>
            </section>
          )}
        </div>
      </div>
      <Dialog
        title={libraryForm?.id ? "编辑媒体库" : "添加媒体目录"}
        open={!!libraryForm}
        onClose={() => setLibraryForm(null)}
      >
        {libraryForm && (
          <form onSubmit={saveLibrary} className="form-stack">
            <Field label="媒体库名称">
              <input
                required
                value={libraryForm.name}
                onChange={(e) =>
                  setLibraryForm({ ...libraryForm, name: e.target.value })
                }
                placeholder="例如：我的番剧"
              />
            </Field>
            <Field label="媒体类型">
              <select
                disabled={!!libraryForm.id}
                value={libraryForm.kind}
                onChange={(e) =>
                  setLibraryForm({ ...libraryForm, kind: e.target.value })
                }
              >
                <option value="tv">剧集</option>
                <option value="movie">电影</option>
              </select>
            </Field>
            <Field label="容器内目录">
              <PathInput
                value={libraryForm.path}
                onChange={(v) => setLibraryForm({ ...libraryForm, path: v })}
              />
            </Field>
            <Button
              type="button"
              variant="outline"
              onClick={() =>
                run(async () => {
                  const data = await post("/paths/check", {
                    path: libraryForm.path,
                  });
                  if (!data.writable)
                    throw new Error("目录可读，但没有写入权限");
                  return data;
                }, "目录读写检查通过")
              }
            >
              检查目录权限
            </Button>
            <Field label="扫描间隔（分钟）">
              <input
                type="number"
                min="5"
                required
                value={libraryForm.scan_minutes}
                onChange={(e) =>
                  setLibraryForm({
                    ...libraryForm,
                    scan_minutes: Number(e.target.value),
                  })
                }
              />
            </Field>
            <CheckBox
              label="扫描后自动移动并归档（可选，默认关闭）"
              checked={libraryForm.auto_organize}
              onChange={(v) =>
                setLibraryForm({ ...libraryForm, auto_organize: v })
              }
            />
            <div className="dialog-footer">
              <Button disabled={busy}>保存媒体库</Button>
            </div>
          </form>
        )}
      </Dialog>
      <Dialog
        title={downloaderForm?.id ? "编辑下载器" : "接入下载器"}
        open={!!downloaderForm}
        onClose={() => setDownloaderForm(null)}
        wide
      >
        {downloaderForm && (
          <form onSubmit={saveDownloader} className="form-stack">
            <div className="form-grid">
              <Field label="名称">
                <input
                  required
                  value={downloaderForm.name}
                  onChange={(e) =>
                    setDownloaderForm({
                      ...downloaderForm,
                      name: e.target.value,
                    })
                  }
                />
              </Field>
              <Field label="类型">
                <select
                  disabled={!!downloaderForm.id}
                  value={downloaderForm.kind}
                  onChange={(e) =>
                    setDownloaderForm({
                      ...downloaderForm,
                      kind: e.target.value,
                    })
                  }
                >
                  <option value="qbittorrent">qBittorrent</option>
                  <option value="transmission">Transmission</option>
                  <option value="aria2">aria2</option>
                </select>
              </Field>
            </div>
            <Field label="WebUI / RPC 地址">
              <input
                type="url"
                required
                value={downloaderForm.url}
                onChange={(e) =>
                  setDownloaderForm({ ...downloaderForm, url: e.target.value })
                }
                placeholder="http://192.168.1.10:8081"
              />
            </Field>
            <div className="form-grid">
              {(downloaderForm.kind === "aria2"
                ? ["token"]
                : ["username", "password"]
              ).map((key) => (
                <Field
                  key={key}
                  label={
                    { token: "RPC 密钥", username: "用户名", password: "密码" }[
                      key
                    ] || key
                  }
                  hint={downloaderForm.id ? "留空保留已保存的值" : ""}
                >
                  <input
                    type={key === "username" ? "text" : "password"}
                    autoComplete="off"
                    value={downloaderForm.credentials[key] || ""}
                    onChange={(e) => {
                      const credentials = { ...downloaderForm.credentials };
                      if (e.target.value) credentials[key] = e.target.value;
                      else delete credentials[key];
                      setDownloaderForm({ ...downloaderForm, credentials });
                    }}
                  />
                </Field>
              ))}
            </div>
            <div className="form-grid">
              <Field label="下载器中的保存目录">
                <input
                  value={downloaderForm.options.save_path || ""}
                  onChange={(e) =>
                    setDownloaderForm({
                      ...downloaderForm,
                      options: {
                        ...downloaderForm.options,
                        save_path: e.target.value,
                      },
                    })
                  }
                  placeholder="/downloads"
                />
              </Field>
              <Field label="完成后处理">
                <select
                  value={downloaderForm.options.archive_policy || "immediate"}
                  onChange={(e) =>
                    setDownloaderForm({
                      ...downloaderForm,
                      options: {
                        ...downloaderForm.options,
                        archive_policy: e.target.value,
                      },
                    })
                  }
                >
                  <option value="immediate">停止任务并归档</option>
                  <option value="seed">做种达标后归档</option>
                </select>
              </Field>
            </div>
            {downloaderForm.options.archive_policy === "seed" && (
              <div className="form-grid">
                <Field label="目标分享率">
                  <input
                    type="number"
                    min="0.1"
                    step="0.1"
                    value={downloaderForm.options.seed_ratio ?? 1}
                    onChange={(e) =>
                      setDownloaderForm({
                        ...downloaderForm,
                        options: {
                          ...downloaderForm.options,
                          seed_ratio: Number(e.target.value),
                        },
                      })
                    }
                  />
                </Field>
                {downloaderForm.kind !== "aria2" && (
                  <Field label="或做种时长（分钟，0 表示不限）">
                    <input
                      type="number"
                      min="0"
                      value={downloaderForm.options.seed_minutes ?? 0}
                      onChange={(e) =>
                        setDownloaderForm({
                          ...downloaderForm,
                          options: {
                            ...downloaderForm.options,
                            seed_minutes: Number(e.target.value),
                          },
                        })
                      }
                    />
                  </Field>
                )}
              </div>
            )}
            <div className="section-title">
              <h3>路径映射</h3>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() =>
                  setDownloaderForm({
                    ...downloaderForm,
                    options: {
                      ...downloaderForm.options,
                      path_mappings: [
                        ...(downloaderForm.options.path_mappings || []),
                        { remote: "", local: "" },
                      ],
                    },
                  })
                }
              >
                <Plus size={15} />
                添加映射
              </Button>
            </div>
            {downloaderForm.options.path_mappings?.map((m: Row, i: number) => (
              <div className="path-mapping-row" key={i}>
                <div className="section-title">
                  <h3>路径映射 {i + 1}</h3>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    aria-label={`删除第 ${i + 1} 条路径映射`}
                    onClick={() =>
                      setDownloaderForm({
                        ...downloaderForm,
                        options: {
                          ...downloaderForm.options,
                          path_mappings:
                            downloaderForm.options.path_mappings.filter(
                              (_: Row, n: number) => n !== i,
                            ),
                        },
                      })
                    }
                  >
                    <Trash2 size={15} />
                    删除映射
                  </Button>
                </div>
                <div className="form-grid">
                  <Field label="下载器看到的目录">
                    <input
                      required
                      value={m.remote}
                      onChange={(e) =>
                        setDownloaderForm({
                          ...downloaderForm,
                          options: {
                            ...downloaderForm.options,
                            path_mappings:
                              downloaderForm.options.path_mappings.map(
                                (v: Row, n: number) =>
                                  n === i
                                    ? { ...v, remote: e.target.value }
                                    : v,
                              ),
                          },
                        })
                      }
                    />
                  </Field>
                  <Field label="AniTrack 看到的目录">
                    <PathInput
                      value={m.local}
                      onChange={(v) =>
                        setDownloaderForm({
                          ...downloaderForm,
                          options: {
                            ...downloaderForm.options,
                            path_mappings:
                              downloaderForm.options.path_mappings.map(
                                (m: Row, n: number) =>
                                  n === i ? { ...m, local: v } : m,
                              ),
                          },
                        })
                      }
                    />
                  </Field>
                </div>
              </div>
            ))}
            {!downloaderForm.options.path_mappings?.length && (
              <p className="muted">
                未设置路径映射，直接使用下载器返回的文件路径。
              </p>
            )}
            <div className="callout">
              例如下载器使用 /downloads，而本应用挂载为
              /data/downloads，则添加这两个前缀的映射。
            </div>
            <div className="dialog-footer">
              <Button disabled={busy}>保存连接</Button>
            </div>
          </form>
        )}
      </Dialog>
      <Dialog
        title="下载器运行设置"
        description=""
        open={!!remoteConfig}
        onClose={() => setRemoteConfig(null)}
      >
        {remoteConfig && (
          <div className="form-stack">
            {Object.entries(remoteConfig.values).map(([key, value]) => (
              <Field key={key} label={key}>
                {typeof value === "boolean" ? (
                  <CheckBox
                    label="启用"
                    checked={value}
                    onChange={(v) =>
                      setRemoteConfig({
                        ...remoteConfig,
                        values: { ...remoteConfig.values, [key]: v },
                      })
                    }
                  />
                ) : (
                  <input
                    type={typeof value === "number" ? "number" : "text"}
                    value={String(value)}
                    onChange={(e) =>
                      setRemoteConfig({
                        ...remoteConfig,
                        values: {
                          ...remoteConfig.values,
                          [key]:
                            typeof value === "number"
                              ? Number(e.target.value)
                              : e.target.value,
                        },
                      })
                    }
                  />
                )}
              </Field>
            ))}
            <div className="dialog-footer">
              <Button
                disabled={busy}
                onClick={async () => {
                  const result = await run(
                    () =>
                      put(
                        `/downloaders/${remoteConfig.id}/configuration`,
                        remoteConfig.values,
                      ),
                    "下载器设置已更新",
                  );
                  if (result) setRemoteConfig(null);
                }}
              >
                应用到下载器
              </Button>
            </div>
          </div>
        )}
      </Dialog>
      <Dialog
        title="添加 RSS 来源"
        open={feedForm}
        onClose={() => setFeedForm(false)}
      >
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            const result = await run(
              () => post("/feeds", feed),
              "RSS 已添加并开始抓取",
            );
            if (result) {
              setFeedForm(false);
              setFeed({ name: "", url: "" });
            }
          }}
          className="form-stack"
        >
          <Field label="来源名称">
            <input
              required
              value={feed.name}
              onChange={(e) => setFeed({ ...feed, name: e.target.value })}
            />
          </Field>
          <Field label="RSS 地址">
            <input
              type="url"
              required
              value={feed.url}
              onChange={(e) => setFeed({ ...feed, url: e.target.value })}
            />
          </Field>
          <div className="dialog-footer">
            <Button disabled={busy}>添加来源</Button>
          </div>
        </form>
      </Dialog>
      <Dialog
        title={ruleEditingId ? "编辑 Kazumi 规则" : "自定义安装 Kazumi 规则"}
        description=""
        open={ruleForm}
        onClose={() => setRuleForm(false)}
        wide
      >
        <div className="form-stack">
          <Field
            label="选择 JSON 文件"
            hint="支持 Kazumi 单个规则文件，最大 4 MB。"
          >
            <input
              type="file"
              accept=".json,application/json"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (!file) return;
                run(async () => {
                  if (file.size > 4 * 1024 * 1024)
                    throw new Error("规则文件超过 4 MB");
                  const document = JSON.parse(
                    (await file.text()).replace(/^\uFEFF/, ""),
                  );
                  setRuleDoc(JSON.stringify(document, null, 2));
                  if (!ruleEditingId) setRuleSource("");
                  return true;
                }, "文件已读取，校验并保存后完成安装");
                e.target.value = "";
              }}
            />
          </Field>
          <Field label="规则文件地址">
            <input
              value={ruleSource}
              onChange={(e) => setRuleSource(e.target.value)}
              placeholder="https://…/rule.json"
            />
          </Field>
          <Field label="规则 JSON">
            <textarea
              className="code-editor"
              rows={12}
              value={ruleDoc}
              onChange={(e) => setRuleDoc(e.target.value)}
              placeholder={'{"name":"我的来源", "baseURL":"https://…", …}'}
            />
          </Field>
          <div className="dialog-footer">
            <Button
              disabled={busy}
              onClick={async () => {
                const result = await run(() => {
                  const data = {
                    source_url: ruleSource,
                    document: ruleDoc ? JSON.parse(ruleDoc) : undefined,
                  };
                  if (ruleEditingId && !data.document)
                    throw new Error("请填写规则 JSON");
                  return ruleEditingId
                    ? put(`/rules/${ruleEditingId}`, data)
                    : post("/rules", data);
                }, "规则已保存");
                if (result) setRuleForm(false);
              }}
            >
              校验并保存
            </Button>
          </div>
        </div>
      </Dialog>
      <Dialog
        title={`测试来源 · ${ruleTest?.name || ""}`}
        open={!!ruleTest}
        onClose={() => setRuleTest(null)}
      >
        <form
          className="search-toolbar"
          onSubmit={async (e) => {
            e.preventDefault();
            const result = await run(
              () =>
                api(
                  `/rules/${ruleTest?.id}/search?q=${encodeURIComponent(testQuery)}`,
                ),
              "",
            );
            if (result) setTestResults(result);
          }}
        >
          <input
            required
            value={testQuery}
            onChange={(e) => setTestQuery(e.target.value)}
            placeholder="输入作品名称"
          />
          <Button disabled={busy}>运行测试</Button>
        </form>
        {testResults.map((r, i) => (
          <div className="resource-row" key={i}>
            <Check size={16} />
            <div>
              <strong>{r.title}</strong>
              <small>{r.source}</small>
            </div>
          </div>
        ))}
      </Dialog>
    </>
  );
}
