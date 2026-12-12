import { test, expect, type Page } from "@playwright/test";
import { authenticate } from "./auth";

async function plays(page: Page) {
  const video = page.locator(".video-player video");
  await expect(video).toBeVisible();
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.readyState), { timeout: 15000 }).toBeGreaterThan(1);
  await video.evaluate((v: HTMLVideoElement) => { v.muted = true; return v.play(); });
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(1);
  return video;
}

async function fixtureFor(page: Page, scope: string) {
  const response = await page.request.post(`/fixtures/playback/${scope}`);
  expect(response.ok(), await response.text()).toBeTruthy();
  const result = await response.json();
  expect(result.work_id).toBeTruthy();
  return result;
}

for (const mode of ["local", "website"]) test(`${mode} 进度保存到 NAS，空白浏览器恢复选集和时间`, async ({ page, browser }, info) => {
  await authenticate(page);
  const fixture = await fixtureFor(page, `${info.project.name}-resume-${mode}`);
  const watch = `/watch?work=${fixture.work_id}&title=${encodeURIComponent(fixture.title)}`;
  await page.goto(watch);
  await plays(page);
  if (mode === "local") await page.getByLabel("季", { exact: true }).selectOption("2");
  else {
    await page.getByRole("button", { name: "在线播放", exact: true }).click();
    const group = page.locator(".source-section").filter({ has: page.getByRole("heading", { name: fixture.source, exact: true }) });
    await group.locator(".source-card").click();
    await plays(page);
    await page.getByRole("button", { name: "第2集", exact: true }).click();
  }
  const video = await plays(page);
  await video.evaluate((v: HTMLVideoElement) => { v.pause(); v.currentTime = 6; });
  const progressURL = `/api/v1/playback/progress?context=${encodeURIComponent(`anitrick:watch:${fixture.work_id}`)}`;
  await expect.poll(async () => (await (await page.request.get(progressURL)).json())?.position).toBeGreaterThanOrEqual(6);
  const saved = await (await page.request.get(progressURL)).json();
  expect(saved.selection.mode).toBe(mode);
  await page.getByRole("button", { name: "返回", exact: true }).click();
  const context = await browser.newContext({ baseURL: "http://127.0.0.1:8099", viewport: info.project.use.viewport,
    isMobile: info.project.use.isMobile, hasTouch: info.project.use.hasTouch });
  try {
    await context.addCookies(await page.context().cookies());
    const fresh = await context.newPage();
    await fresh.goto("/");
    expect(await fresh.evaluate(key => localStorage.getItem(`anitrick:playback:${key}`), saved.media_key)).toBeNull();
    await fresh.goto(watch);
    if (mode === "local") await expect(fresh.getByLabel("季", { exact: true })).toHaveValue("2");
    else await expect(fresh.getByRole("button", { name: "第2集", exact: true })).toHaveAttribute("aria-current", "true");
    const restored = fresh.locator(".video-player video");
    await expect(restored).toBeVisible();
    await expect.poll(() => restored.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThanOrEqual(6);
    await restored.evaluate((v: HTMLVideoElement) => { v.muted = true; v.currentTime = v.duration - 0.3; return v.play(); });
    await expect.poll(async () => (await (await fresh.request.get(progressURL)).json())?.completed).toBe(true);
    await fresh.reload();
    const replay = fresh.locator(".video-player video");
    await expect.poll(() => replay.evaluate((v: HTMLVideoElement) => v.readyState)).toBeGreaterThan(1);
    expect(await replay.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeLessThan(5);
  } finally { await context.close(); }
});

test("独立播放页搜索 HTTP / HLS、刷新选集与返回，不创建下载", async ({ page }, info) => {
  await authenticate(page);
  const response = await page.request.post(`/fixtures/playback/${info.project.name}`);
  expect(response.ok()).toBeTruthy();
  const fixture = await response.json();
  const worksBefore = await (await page.request.get("/api/v1/works")).json();
  const downloadsBefore = await (await page.request.get("/api/v1/downloads")).json();
  await page.route("**/api/v1/discover?*", route => route.fulfill({ json: [{ external_id: `playback-${info.project.name}`, title: fixture.title, kind: "tv" }] }));
  await page.goto("/discover");
  const card = page.locator(".work-card");
  await card.hover();
  await expect(card.getByRole("button", { name: "录入", exact: true })).toBeVisible();
  await card.getByRole("button", { name: "播放", exact: true }).click();
  await expect(page).toHaveURL(/\/watch\?/);
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.locator(".sidebar")).toHaveCount(0);
  const group = page.locator(".source-section").filter({ has: page.getByRole("heading", { name: fixture.source, exact: true }) });
  const resolution = page.waitForResponse(r => r.url().endsWith("/playback/resolve"));
  await group.locator(".source-card").click();
  const first = await (await resolution).json();
  const video = await plays(page);
  await video.evaluate((v: HTMLVideoElement) => { v.currentTime = 9; });
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(9.1);
  const refreshed = page.waitForResponse(r => r.url().endsWith("/playback/resolve"));
  await video.evaluate((v: HTMLVideoElement) => {
    Object.defineProperty(v, "error", { configurable: true, value: { code: 2 } });
    v.dispatchEvent(new Event("error"));
  });
  expect((await refreshed).ok()).toBeTruthy();
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThanOrEqual(9);
  await page.getByRole("button", { name: "第2集", exact: true }).click();
  await plays(page);
  await page.reload();
  await expect(page.getByRole("button", { name: "第2集", exact: true })).toHaveAttribute("aria-current", "true");
  await plays(page);
  await expect.poll(async () => (await page.request.get(first.url)).status()).toBe(410);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const playerBox = await page.locator(".watch-stage").boundingBox();
  const sideBox = await page.locator(".watch-sidebar").boundingBox();
  expect(info.project.name === "desktop" ? sideBox!.x >= playerBox!.x + playerBox!.width : sideBox!.y >= playerBox!.y + playerBox!.height).toBe(true);
  await page.screenshot({ path: `test-results/${info.project.name}-playback.png`, fullPage: true });
  await page.getByRole("button", { name: "返回", exact: true }).click();
  await expect(page).toHaveURL(/\/discover$/);
  await expect(page.locator("video")).toHaveCount(0);
  expect(await (await page.request.get("/api/v1/works")).json()).toHaveLength(worksBefore.length);
  expect(await (await page.request.get("/api/v1/downloads")).json()).toHaveLength(downloadsBefore.length);
});

test("本地播放按季切换，支持进度跳转", async ({ page }, info) => {
  await authenticate(page);
  const fixture = await fixtureFor(page, `${info.project.name}-local`);
  await page.goto("/");
  const card = page.locator(".work-card").filter({ has: page.getByRole("heading", { name: fixture.title, exact: true }) });
  await card.hover();
  await expect(card.getByRole("button", { name: "详情", exact: true })).toBeVisible();
  await card.getByRole("button", { name: "播放", exact: true }).click();
  const video = await plays(page);
  await video.evaluate((v: HTMLVideoElement) => { v.currentTime = 8; });
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(8.1);
  const first = await video.getAttribute("src");
  await page.getByLabel("季", { exact: true }).selectOption("2");
  await plays(page);
  expect(await video.getAttribute("src")).not.toBe(first);
  await page.reload();
  await expect(page.getByLabel("季", { exact: true })).toHaveValue("2");
  await plays(page);
  await page.getByRole("button", { name: "返回", exact: true }).click();
  await expect(page).toHaveURL("http://127.0.0.1:8099/");
  await card.hover();
  await card.getByRole("button", { name: "详情", exact: true }).click();
  await page.getByRole("dialog", { name: "作品详情", exact: true }).getByRole("button", { name: "播放", exact: true }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await plays(page);
  await page.goBack();
  await expect(page.getByRole("dialog", { name: "作品详情", exact: true })).toBeVisible();
  await expect(page.locator("video")).toHaveCount(0);
});

test("追番卡片取消、恢复，设置中搜索更换来源", async ({ page }, info) => {
  await authenticate(page);
  const fixture = await fixtureFor(page, `${info.project.name}-follow`);
  const other = await fixtureFor(page, `${info.project.name}-other`);
  const response = await page.request.post("/api/v1/subscriptions", { headers: { "X-Anitrick-Request": "1" }, data: {
    kind: "kazumi", work_id: fixture.work_id, library_id: fixture.library_id, season: 1,
    binding: { rule_id: fixture.rule_id, source: fixture.page, road: 0 }, schedule_kind: "daily",
  } });
  expect(response.ok()).toBeTruthy();
  await page.goto("/subscriptions");
  await expect(page.getByRole("button", { name: "全部", exact: true })).toHaveCount(0);
  const card = page.locator(".subscription-card").filter({ has: page.getByRole("heading", { name: fixture.title, exact: true }) });
  await card.getByRole("button", { name: "取消追番", exact: true }).click();
  await expect(card).toHaveCount(0);
  await page.getByRole("button", { name: "已取消", exact: true }).click();
  await card.getByRole("button", { name: "恢复追番", exact: true }).click();
  await expect(card).toHaveCount(0);
  await page.getByRole("button", { name: "追番", exact: true }).click();
  await card.getByRole("button", { name: "编辑追番", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "搜索", exact: true }).click();
  const group = page.locator(".source-section").filter({ has: page.getByRole("heading", { name: other.source, exact: true }) });
  await group.locator(".source-card").click();
  await expect(page.getByLabel("作品页面", { exact: true })).toHaveValue(other.page);
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  const subscriptions = await (await page.request.get("/api/v1/subscriptions")).json();
  expect(subscriptions.find((s: any) => s.work_id === fixture.work_id).binding.rule_id).toBe(other.rule_id);
});
