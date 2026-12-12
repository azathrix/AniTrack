import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { api, type Row } from "../api";
import { CheckBox, useAction } from "./shared";
import { Button } from "./ui/button";

declare global {
  interface Window {
    aniTrack?: {
      chooseFolder(): Promise<string | null>;
      startup(enabled?: boolean): Promise<boolean>;
      openConfig(): Promise<void>;
      openReleases(): Promise<void>;
      update(): Promise<void>;
    };
  }
}

export function VersionSettings() {
  const desktop = window.aniTrack;
  const [result, setResult] = useState<Row>();
  const [startup, setStartup] = useState(false);
  const [loading, setLoading] = useState(false);
  const { run, busy } = useAction([]);
  useEffect(() => {
    void desktop?.startup().then(setStartup);
  }, [desktop]);
  async function check() {
    setResult(await run(() => api<Row>("/version/latest"), ""));
  }
  async function update() {
    setLoading(true);
    try {
      await run(() => desktop!.update(), "");
    } finally {
      setLoading(false);
    }
  }
  return (
    <>
      <div className="settings-item">
        <span className="item-icon">
          <RefreshCw size={22} />
        </span>
        <div>
          <strong>{desktop ? "Windows 客户端" : "服务器版"}</strong>
          <small>
            {result
              ? result.available
                ? "发现新版本 v" + result.latest
                : "已是最新版"
              : "GitHub 正式版"}
          </small>
          {result?.available && !desktop && (
            <small>备份配置后更新镜像并重新创建容器。</small>
          )}
        </div>
        <Button variant="outline" disabled={busy} onClick={check}>
          检查更新
        </Button>
      </div>
      <div className="toolbar-actions">
        {desktop ? (
          <>
            <CheckBox
              label="开机启动到托盘"
              checked={startup}
              onChange={(value) => void desktop.startup(value).then(setStartup)}
            />
            <Button variant="outline" onClick={() => desktop.openConfig()}>
              配置目录
            </Button>
            <Button variant="outline" onClick={() => desktop.openReleases()}>
              发布记录
            </Button>
            {result?.available && (
              <Button disabled={busy} onClick={update}>
                {loading ? "下载并校验中…" : "下载更新"}
              </Button>
            )}
          </>
        ) : (
          result && (
            <a href={result.url} target="_blank" rel="noreferrer">
              查看发布与升级说明
            </a>
          )
        )}
      </div>
    </>
  );
}
