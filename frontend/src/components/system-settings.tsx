import { VersionSettings } from "./version-settings";
import { Database } from "lucide-react";
import { post, type Row } from "../api";
import { Button } from "./ui/button";
import { Badge, useAction } from "./shared";

export function SystemSettings({ config }: { config?: Row }) {
  const { run, busy } = useAction([]);
  return (
    <section className="settings-panel">
      <div className="section-title">
        <div>
          <h2>系统维护</h2>
          <p>数据库、配置和缓存存放在持久化配置目录。</p>
        </div>
        <Badge state="collected">v{config?.version}</Badge>
      </div>
      <VersionSettings />
      <div className="settings-item">
        <span className="item-icon">
          <Database size={22} />
        </span>
        <div>
          <strong>数据库快照</strong>
          <small>保存到配置目录的 backups 文件夹。</small>
        </div>
        <Button
          variant="outline"
          disabled={busy}
          onClick={() =>
            run(() => post("/system/backup"), "数据库快照已保存到配置目录")
          }
        >
          创建备份
        </Button>
      </div>
      <div className="callout">
        完整备份请保存整个配置目录，其中 secret.key
        用于解密下载器与元数据凭据。升级前会自动创建数据库快照。
      </div>
      <dl className="system-facts">
        <dt>数据库</dt>
        <dd>SQLite · WAL</dd>
        <dt>媒体探测与封装</dt>
        <dd>FFmpeg / ffprobe</dd>
        <dt>网页解析</dt>
        <dd>{config?.resolver ? "已配置独立解析服务" : "未启用（可选）"}</dd>
        <dt>文件访问范围</dt>
        <dd>{config?.roots.join("、")}</dd>
      </dl>
    </section>
  );
}
