const test = require("node:test");
const assert = require("node:assert/strict");
const { mkdtemp, readFile, rm, readdir } = require("node:fs/promises");
const { tmpdir } = require("node:os");
const path = require("node:path");
const { createHash } = require("node:crypto");
const { assetFor, download } = require("./updates.cjs");

const tag_name = "v0.10.0";
const assets = ["AniTrack-Setup.exe", "AniTrack-Portable.zip"].map((name) => ({
  name,
  digest: "sha256:" + createHash("sha256").update("payload").digest("hex"),
  browser_download_url:
    "https://github.com/azathrix/AniTrack/releases/download/v0.10.0/" + name,
}));
const release = { tag_name, assets };

test("only newer stable packages from our repository", () => {
  assert.equal(assetFor(release, "0.2.0", true).name, assets[0].name);
  assert.equal(assetFor(release, "0.2.0", false).name, assets[1].name);
  assert.throws(() => assetFor(release, "1.0.0", true));
  assert.throws(() =>
    assetFor({ ...release, prerelease: true }, "0.2.0", true),
  );
  assert.throws(() =>
    assetFor(
      {
        ...release,
        assets: [{ ...assets[0], browser_download_url: "https://example.com" }],
      },
      "0.2.0",
      true,
    ),
  );
});
test("reject corrupted update without keeping an executable", async () => {
  const dir = await mkdtemp(path.join(tmpdir(), "anitrack-updates-"));
  const net = (body) => ({
    fetch: async (url) =>
      url.includes("api.github.com")
        ? Response.json(release)
        : new Response(body),
  });
  try {
    await assert.rejects(download(net("bad"), "0.2.0", true, dir), /校验/);
    assert.equal((await readdir(dir, { recursive: true })).length, 1);
    const file = await download(net("payload"), "0.2.0", true, dir);
    assert.equal(await readFile(file, "utf8"), "payload");
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});
