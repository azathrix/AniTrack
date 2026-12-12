import { useState } from "react";
import { put } from "../api";
import { Button } from "./ui/button";
import { CheckBox, Field, useAction } from "./shared";

const fields = [
  ["downloads", "同时下载集数", 1, 6],
  ["connections", "单集并发连接", 1, 12],
  ["fragment_retries", "单分片重试次数", 1, 20],
  ["connect_timeout", "连接超时（秒）", 3, 120],
  ["read_timeout", "读取超时（秒）", 5, 300],
  ["cache_mb", "播放缓存（MB）", 0, 1024],
] as const;
type Options = Record<(typeof fields)[number][0], number> & {
  auto_recover: boolean;
  playback_first: boolean;
};

export function TransferSettings({ value }: { value?: Options }) {
  const [changes, setChanges] = useState<
    Partial<Record<keyof Options, number | boolean | string>>
  >({});
  const { run, busy } = useAction(["settings"]);
  if (!value) return null;
  const config = { ...value, ...changes };
  return (
    <form
      className="settings-panel"
      onSubmit={(event) => {
        event.preventDefault();
        void run(
          () => put("/settings/transfer", config),
          "下载与播放设置已保存",
        );
      }}
    >
      <h2>内置下载与播放</h2>
      <div className="form-grid">
        {fields.map(([key, label, min, max]) => (
          <Field key={key} label={label}>
            <input
              type="number"
              required
              min={min}
              max={max}
              value={String(config[key])}
              onChange={(event) =>
                setChanges({ ...changes, [key]: event.target.value })
              }
            />
          </Field>
        ))}
      </div>
      <CheckBox
        label="网络中断后自动恢复下载"
        checked={Boolean(config.auto_recover)}
        onChange={(auto_recover) => setChanges({ ...changes, auto_recover })}
      />
      <CheckBox
        label="播放时降低下载并发"
        checked={Boolean(config.playback_first)}
        onChange={(playback_first) =>
          setChanges({ ...changes, playback_first })
        }
      />
      <Button disabled={busy}>保存下载与播放设置</Button>
    </form>
  );
}
