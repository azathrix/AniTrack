const { createHash } = require("node:crypto");
const fs = require("node:fs/promises");
const path = require("node:path");
const { pipeline } = require("node:stream/promises");
const { createWriteStream } = require("node:fs");

const repo = "azathrix/AniTrack";
function assetFor(release, current, installed) {
  const tag = release.tag_name;
  if (release.draft || release.prerelease || !/^v\d+\.\d+\.\d+$/.test(tag))
    throw Error("版本格式不正确");
  const previous = current.split(".").map(Number);
  const change = tag
    .slice(1)
    .split(".")
    .map((v, i) => Number(v) - previous[i])
    .find((n) => n !== 0);
  if (!(change > 0)) throw Error("已是最新版");
  const name = installed ? "AniTrack-Setup.exe" : "AniTrack-Portable.zip";
  const url =
    "https://github.com/" + repo + "/releases/download/" + tag + "/" + name;
  const asset = release.assets.find(
    (a) => a.name === name && a.browser_download_url === url,
  );
  if (!asset || !/^sha256:[a-f0-9]{64}$/.test(asset.digest))
    throw Error("缺少可校验的更新包，请查看发布页");
  return { name, url, digest: asset.digest, tag };
}

async function download(net, current, installed, directory) {
  const response = await net.fetch(
    "https://api.github.com/repos/" + repo + "/releases/latest",
    { signal: AbortSignal.timeout(15000) },
  );
  if (!response.ok) throw Error("无法获取版本信息");
  const asset = assetFor(await response.json(), current, installed);
  const target = path.join(
    await fs.mkdtemp(path.join(directory, "AniTrack-" + asset.tag + "-")),
    asset.name,
  );
  const hash = createHash("sha256");
  try {
    const file = await net.fetch(asset.url, {
      signal: AbortSignal.timeout(1800000),
    });
    if (!file.ok) throw Error("更新包下载失败");
    await pipeline(
      file.body,
      async function* (stream) {
        for await (const chunk of stream) {
          hash.update(chunk);
          yield chunk;
        }
      },
      createWriteStream(target, { flags: "wx" }),
    );
    if ("sha256:" + hash.digest("hex") !== asset.digest)
      throw Error("更新包校验未通过");
    return target;
  } catch (error) {
    await fs.rm(target, { force: true });
    throw error;
  }
}
module.exports = { assetFor, download };
