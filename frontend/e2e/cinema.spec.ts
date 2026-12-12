import { test, expect, type Page } from "@playwright/test";
import { authenticate } from "./auth";

async function playing(page: Page) {
  const video = page.locator(".video-player video");
  await expect(video).toBeVisible({ timeout: 30000 });
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.readyState), { timeout: 25000 }).toBeGreaterThan(1);
  await video.evaluate((v: HTMLVideoElement) => { v.muted = true; return v.play(); });
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime), { timeout: 15000 }).toBeGreaterThan(0.5);
  return video;
}

test("本地影视规则默认安装、统一启停与仓库展示", async ({ page }, info) => {
  await authenticate(page);
  await page.goto("/settings?section=sources");
  const panel = page.locator(".settings-panel").filter({ has: page.getByRole("heading", { name: "规则", exact: true }) });
  await panel.getByRole("button", { name: "影视", exact: true }).click();
  const rules = await (await page.request.get("/api/v1/rules")).json();
  const defaults = rules.filter((r: any) => r.document.catalog_id?.startsWith("vod/"));
  expect(defaults).toHaveLength(4);
  expect(defaults.every((r: any) => r.enabled)).toBe(true);
  await panel.getByLabel("搜索已安装规则").fill("魔都");
  const row = panel.locator(".rule-item").filter({ hasText: "魔都" });
  await row.getByLabel("启用", { exact: true }).click();
  await expect(row.getByLabel("启用", { exact: true })).not.toBeChecked();
  await page.reload();
  await page.getByLabel("搜索已安装规则").fill("魔都");
  await expect(row.getByLabel("启用", { exact: true })).not.toBeChecked();
  await row.getByLabel("启用", { exact: true }).click();
  await expect(row.getByLabel("启用", { exact: true })).toBeChecked();
  await panel.getByRole("button", { name: "规则仓库", exact: true }).click();
  const catalog = page.getByRole("dialog");
  await expect(catalog.locator(".catalog-card")).toHaveCount(4);
  await expect(catalog.getByRole("button", { name: "已安装", exact: true })).toHaveCount(4);
  await expect(catalog.getByRole("button", { name: "刷新", exact: true })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: `test-results/${info.project.name}-bundled-rules.png`, fullPage: true });
});

test("影视来源测试、保存、导入、搜索分页与选集续播", async ({ page }, info) => {
  await authenticate(page);
  let searches = 0;
  page.on("request", request => { if (request.method() === "POST" && request.url().endsWith("/api/v1/resources/search")) searches++; });
  const scope = `${info.project.name}-${Date.now()}`, name = `采集-${scope}`;
  // Prepare a locally generated playable HLS/MP4 sample, not a mocked video element.
  expect((await page.request.post(`/fixtures/playback/vod-${scope}`)).ok()).toBeTruthy();
  const workCount = (await (await page.request.get("/api/v1/works")).json()).length;
  await page.goto("/settings?section=sources");
  const panel = page.locator(".settings-panel").filter({ has: page.getByRole("heading", { name: "规则", exact: true }) });
  await expect(page.getByRole("heading", { name: "影视来源", exact: true })).toHaveCount(0);
  await panel.getByRole("button", { name: "自定义安装", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("规则 JSON", { exact: true }).fill(JSON.stringify({ provider: "maccms", name,
    baseURL: `http://127.0.0.1:8099/fixtures/vod/${scope}`, referer: "http://127.0.0.1:8099/fixtures/play-page/vod" }));
  await dialog.getByRole("button", { name: "测试连接", exact: true }).click();
  await expect(dialog.getByText("连接成功 · 22 个测试结果")).toBeVisible();
  const notSaved = await (await page.request.get("/api/v1/rules")).json();
  expect(notSaved.some((r: any) => r.name === name)).toBe(false);
  await dialog.getByRole("button", { name: "校验并保存", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await page.getByLabel("搜索已安装规则").fill(name);
  await expect(panel.getByRole("heading", { name: new RegExp(name) })).toBeVisible();
  await panel.getByRole("button", { name: "自定义安装", exact: true }).click();
  await dialog.getByLabel("规则 JSON", { exact: true }).fill(JSON.stringify({ sites: [
    { name, type: 1, api: `http://127.0.0.1:8099/fixtures/vod/${scope}/` },
    { name: "脚本", type: 3, api: "https://example.invalid/spider.js" },
    { name: `故障-${scope}`, type: 1, api: `http://127.0.0.1:8099/fixtures/no-vod-${scope}` },
  ] }));
  await dialog.getByRole("button", { name: "校验并保存", exact: true }).click();
  await expect(dialog.getByText("已导入 1 · 已存在 1 · 跳过 1")).toBeVisible();
  await dialog.getByRole("button", { name: "关闭", exact: true }).click();
  await page.goto("/discover");
  await page.getByRole("button", { name: "影视", exact: true }).click();
  await expect(page).toHaveURL(/\/discover\?tab=cinema/);
  await expect(page.locator(".sidebar").getByRole("link", { name: "影视", exact: true })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "来源设置", exact: true })).toHaveCount(0);
  await expect(page.locator(".work-card").first()).toBeVisible();
  await expect(page.locator(".inline-search")).toHaveCount(1);
  expect(searches).toBe(0);
  await page.getByLabel("搜索来源").fill("固定样例");
  await page.getByRole("button", { name: "搜索", exact: true }).click();
  const group = page.locator(".source-section").filter({ has: page.getByRole("heading", { name, exact: true }) });
  await expect(group.locator(".source-card")).toHaveCount(20);
  await group.getByRole("button", { name: "下一页", exact: true }).click();
  await expect(group.locator(".source-card")).toHaveCount(2);
  await page.getByRole("button", { name: "电影", exact: true }).click();
  await expect(group.locator(".source-card")).toHaveCount(11);
  await page.getByRole("button", { name: "剧集", exact: true }).click();
  await expect(group.locator(".source-card")).toHaveCount(11);
  const failure = page.locator(".source-section").filter({ has: page.getByRole("heading", { name: `故障-${scope}`, exact: true }) });
  await expect(failure.locator(".source-error")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: `test-results/${info.project.name}-cinema.png`, fullPage: true });
  await group.locator(".source-card").first().click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page).toHaveURL(/\/discover\/search\?/);
  await page.getByRole("button", { name: "关闭", exact: true }).click();
  await group.locator(".source-card").first().focus();
  const beforePlayScroll = await page.evaluate(() => window.scrollY);
  await group.getByRole("button", { name: "播放", exact: true }).first().click();
  await expect(page).toHaveURL(/\/watch\?/);
  await playing(page);
  await expect(page.getByRole("button", { name: "第02集", exact: true })).toHaveAttribute("aria-current", "true");
  await page.getByRole("button", { name: "第01集", exact: true }).click();
  const video = await playing(page);
  await video.evaluate((v: HTMLVideoElement) => { v.pause(); v.currentTime = 6; });
  const context = new URL(page.url()).searchParams.get("context")!;
  const progressUrl = `/api/v1/playback/progress?context=${encodeURIComponent(context)}`;
  await expect.poll(async () => (await (await page.request.get(progressUrl)).json())?.position).toBeGreaterThanOrEqual(6);
  await page.reload();
  await expect(page.getByRole("button", { name: "第01集", exact: true })).toHaveAttribute("aria-current", "true");
  await expect.poll(() => page.locator("video").evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThanOrEqual(6);
  const saved = await (await page.request.get(progressUrl)).json();
  expect(saved.selection.poster).toContain("/fixtures/vod-poster");
  expect(saved.selection.kind).toBe("tv");
  expect((await (await page.request.get("/api/v1/works")).json()).length).toBe(workCount);
  await page.getByRole("button", { name: "返回", exact: true }).click();
  await expect(page).toHaveURL(/\/discover\/search\?tab=cinema&q=/);
  await expect(page.getByLabel("搜索来源")).toHaveValue("固定样例");
  await expect(page.getByRole("button", { name: "剧集", exact: true })).toHaveClass("active");
  await expect(group.locator(".source-card")).toHaveCount(11);
  expect(searches).toBe(1);
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeCloseTo(beforePlayScroll, -1);
  await page.reload();
  await expect(group.locator(".source-card")).toHaveCount(11);
  expect(searches).toBe(1);
  await expect(page.getByLabel("搜索来源")).toHaveValue("固定样例");
  await page.goto(`/cinema?q=${encodeURIComponent("固定样例")}`);
  await expect(page).toHaveURL(/\/discover\/search\?.*tab=cinema/);
  await expect(page.getByLabel("搜索来源")).toHaveValue("固定样例");
  await page.getByRole("button", { name: "搜索", exact: true }).click();
  await expect.poll(() => searches).toBe(2);
  await expect(group.locator(".source-card")).toHaveCount(11);
});

test("影视录入、电影下载与剧集选集自动归档", async ({ page }, info) => {
  test.setTimeout(90000);
  await authenticate(page);
  const scope = `${info.project.name}-${Date.now()}`;
  const fixture = await (await page.request.post(`/fixtures/vod-library/${scope}`)).json();
  await page.goto("/discover?tab=cinema");
  await page.getByLabel("搜索来源").fill("影视");
  await page.getByRole("button", { name: "搜索", exact: true }).click();
  const group = page.locator(".source-section").filter({ has: page.getByRole("heading", { name: fixture.name, exact: true }) });
  await expect(group.locator(".source-result")).toHaveCount(20);
  for (const [kind, index] of [["movie", 1], ["tv", 0]] as const) {
    const card = group.locator(".source-result").nth(index);
    // Keyboard focus also reveals the two card actions on desktop.
    await card.locator(".source-card").focus();
    if (kind === "movie") await card.getByRole("button", { name: "录入", exact: true }).click();
    else {
      await card.getByRole("button", { name: "播放", exact: true }).click();
      await playing(page);
      await page.getByRole("button", { name: "第01集", exact: true }).click();
      await page.getByRole("button", { name: "下载", exact: true }).click();
    }
    const dialog = page.getByRole("dialog").last();
    await expect(dialog.getByLabel("入库类型")).toHaveValue(kind);
    const footer = dialog.locator(":scope > .source-import-footer");
    await expect(footer).toBeVisible();
    const footerBefore = await footer.boundingBox();
    await dialog.locator(".dialog-body").evaluate(element => { element.scrollTop = element.scrollHeight; });
    expect((await footer.boundingBox())?.y).toBe(footerBefore?.y);
    await dialog.getByLabel("媒体库", { exact: true }).selectOption(fixture.libraries[kind]);
    if (kind === "tv") await dialog.getByLabel("目标季").fill("2");
    else await expect(dialog.getByLabel("目标季")).toHaveCount(0);
    const identity = `88${Date.now()}${index}`;
    await page.route("**/api/v1/metadata/search?*", route => route.fulfill({ json: [
      { provider: "tmdb", external_id: identity, title: `影视录入-${identity}`, kind, year: 2026 },
    ] }), { times: 1 });
    await dialog.getByRole("button", { name: "搜索", exact: true }).click();
    await dialog.locator(".source-card").click();
    const before = await (await page.request.get("/api/v1/works")).json();
    expect(before.some((w: any) => w.external_ids.tmdb === identity)).toBe(false);
    await dialog.getByRole("button", { name: kind === "movie" ? "录入" : "下一步", exact: true }).click();
    const detail = page.getByRole("dialog");
    if (kind === "movie") await expect(detail.getByRole("heading", { name: "作品详情", exact: true })).toBeVisible();
    else {
      await expect(detail.getByLabel("下载 第01集", { exact: true })).toBeChecked();
      await expect(detail).toHaveCount(1);
    }
    const works = await (await page.request.get("/api/v1/works")).json();
    const work = works.find((w: any) => w.external_ids.tmdb === identity);
    expect(work).toMatchObject({ kind, library_id: fixture.libraries[kind] });
    expect((await (await page.request.get("/api/v1/downloads")).json()).filter((t: any) => t.work_id === work.id)).toHaveLength(0);
    if (kind === "movie") {
      await detail.getByRole("button", { name: "关闭", exact: true }).click();
      await expect(card.locator(".cover-label")).toHaveText("已加入媒体库");
      await card.locator(".source-card").focus();
      await expect(card.getByRole("button", { name: "详情", exact: true })).toBeVisible();
      // Playback's download action reuses the saved identity, library and source.
      await card.getByRole("button", { name: "播放", exact: true }).click();
      await playing(page);
      await page.getByRole("button", { name: "下载", exact: true }).click();
    }
    const download = page.getByRole("dialog").last();
    await download.getByRole("button", { name: "调整", exact: true }).click();
    await expect(download.getByLabel("关联作品")).toHaveValue(work.id);
    if (kind === "movie") {
      await expect(download.getByLabel("下载 正片", { exact: true })).toBeChecked();
      await expect(download.getByLabel("目标季")).toHaveCount(0);
      await expect(download.getByRole("button", { name: "追番", exact: true })).toHaveCount(0);
      await expect(download.getByLabel("下载 预告", { exact: true })).toBeDisabled();
    } else {
      await expect(download.getByLabel("目标季")).toHaveValue("2");
      await expect(download.getByLabel("下载 第02集", { exact: true })).not.toBeChecked();
      await expect(download.getByLabel("下载 第01集", { exact: true })).toBeChecked();
    }
    await page.screenshot({ path: `test-results/${info.project.name}-${kind}-download.png`, fullPage: true });
    await download.getByRole("button", { name: /^下载所选 \d+ [集项]$/ }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect.poll(async () => (await (await page.request.get("/api/v1/downloads")).json()).find((t: any) => t.work_id === work.id)?.state, { timeout: 30000 }).toBe("archived");
    const stored = await (await page.request.get(`/api/v1/works/${work.id}`)).json();
    expect(stored.files).toHaveLength(1);
    expect(stored.files[0]).toMatchObject({ state: "organized", season: kind === "tv" ? 2 : null, episode: kind === "tv" ? 1 : null });
    if (kind === "movie") expect(stored.episodes).toHaveLength(0);
    await expect(page.locator(".watch-header").getByRole("button", { name: "录入", exact: true })).toHaveCount(0);
    await page.getByRole("button", { name: "返回", exact: true }).click();
    await expect(page.getByLabel("搜索来源")).toHaveValue("影视");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
});

test("热门影视推荐滚动加载，播放下载沿用作品身份", async ({ page }, info) => {
  await authenticate(page);
  const scope = `popular-${info.project.name}-${Date.now()}`;
  const fixture = await (await page.request.post(`/fixtures/vod-library/${scope}`)).json();
  const identity = `88${Date.now()}`;
  let recommendations = 0, metadataSearches = 0;
  page.on("request", request => { if (request.url().includes("/metadata/search?")) metadataSearches++; });
  await page.route("**/api/v1/discover/cinema?*", route => {
    recommendations++;
    const current = Number(new URL(route.request().url()).searchParams.get("page"));
    return route.fulfill({ json: { catalog: "tmdb", errors: [], has_more: current === 1,
      items: Array.from({ length: current === 1 ? 20 : 1 }, (_, n) => ({ provider: "tmdb", kind: "movie", external_id: n === 0 && current === 1 ? identity : `88${current}${n}`,
        title: `热门影视 ${current}-${n}`, poster: "/fixtures/vod-poster", year: 2026, rating: 8.8 })) } });
  });
  await page.goto("/discover?tab=cinema");
  await expect(page.locator(".work-card")).toHaveCount(20);
  await expect(page.locator(".work-card").first()).toContainText("★ 8.8");
  await page.locator(".discovery-load-more").scrollIntoViewIfNeeded();
  await expect(page.locator(".work-card")).toHaveCount(21);
  await expect(page.locator(".discovery-load-more")).toHaveCount(0);
  const card = page.locator(".work-card").first();
  await card.locator(".work-cover").click();
  await expect(page.getByRole("dialog", { name: "发现作品", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "关闭", exact: true }).click();
  await card.locator(".work-cover").focus();
  await card.getByRole("button", { name: "播放", exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`tmdb=${identity}`));
  const group = page.locator(".source-section").filter({ has: page.getByRole("heading", { name: fixture.name, exact: true }) });
  await group.locator(".source-card").nth(1).click();
  await playing(page);
  await page.getByRole("button", { name: "下载", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByLabel("入库类型")).toHaveValue("movie");
  await expect(dialog.locator('.source-card[aria-pressed="true"]')).toHaveCount(1);
  await dialog.getByLabel("媒体库", { exact: true }).selectOption(fixture.libraries.movie);
  await dialog.getByRole("button", { name: "下一步", exact: true }).click();
  await expect(dialog.getByLabel("下载 正片", { exact: true })).toBeChecked();
  expect(metadataSearches).toBe(0);
  const works = await (await page.request.get("/api/v1/works")).json();
  expect(works.find((w: any) => w.external_ids.tmdb === identity)).toMatchObject({ kind: "movie", library_id: fixture.libraries.movie });
  await dialog.getByRole("button", { name: "关闭", exact: true }).click();
  const beforeReturn = recommendations;
  await page.getByRole("button", { name: "返回", exact: true }).click();
  await expect(page.locator(".work-card")).toHaveCount(21);
  expect(recommendations).toBe(beforeReturn);
});

test("实际影视来源：搜索、选集、播放", async ({ page }, info) => {
  test.skip(!process.env.LIVE_VOD_API || info.project.name !== "desktop", "显式启用真实来源验证");
  test.setTimeout(120000);
  await authenticate(page);
  const name = `实际影视测试-${Date.now()}`;
  const response = await page.request.post("/api/v1/rules", { headers: { "X-Anitrick-Request": "1" },
    data: { document: { provider: "maccms", name, baseURL: process.env.LIVE_VOD_API } } });
  expect(response.ok()).toBeTruthy();
  const rule = await response.json();
  try {
    await page.goto("/cinema");
    await page.getByLabel("搜索来源").fill(process.env.LIVE_VOD_QUERY || "老友记第一季");
    await page.getByRole("button", { name: "搜索", exact: true }).click();
    const group = page.locator(".source-section").filter({ has: page.getByRole("heading", { name, exact: true }) });
    await expect(group.locator(".source-card").first()).toBeVisible({ timeout: 40000 });
    await group.locator(".source-card").first().focus();
    await group.getByRole("button", { name: "播放", exact: true }).first().click();
    await playing(page);
    const video = page.locator("video");
    await video.evaluate((v: HTMLVideoElement) => { v.currentTime = 30; });
    await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime), { timeout: 30000 }).toBeGreaterThan(30);
    await page.getByRole("button", { name: "返回", exact: true }).click();
  } finally {
    await page.request.put(`/api/v1/rules/${rule.id}`, { headers: { "X-Anitrick-Request": "1" }, data: { enabled: false } });
  }
});
