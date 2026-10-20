import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

test("观看记录按作品分页、续播、清除后不恢复旧缓存", async ({ page }, info) => {
  await authenticate(page);
  const headers = { "X-Anitrick-Request": "1" };
  const clientSession = `history-${info.project.name}-${Date.now()}`;
  expect((await page.request.post("/api/v1/playback/history/cleanup", { headers, data: { all: true } })).ok()).toBeTruthy();
  const fixtureResponse = await page.request.post(`/fixtures/playback/${info.project.name}-history-${Date.now()}`);
  expect(fixtureResponse.ok()).toBeTruthy();
  const fixture = await fixtureResponse.json();
  const work = await (await page.request.get(`/api/v1/works/${fixture.work_id}`)).json();
  const file = work.files.find((f: any) => f.season === 2);
  const context = `anitrick:watch:${work.id}`;
  for (let index = 0; index < 6; index++) {
    const started = await (await page.request.post("/api/v1/playback/progress/session", { headers, data: {
      context: `anitrick:watch:example-${index}`, media_key: `example-${index}`, client_session: clientSession,
    } })).json();
    expect((await page.request.post("/api/v1/playback/progress", { headers, data: {
      context: `anitrick:watch:example-${index}`, media_key: `example-${index}`, position: 42, duration: 1200,
      client_session: clientSession, session_id: started.session_id, sequence: 1,
      selection: { mode: "website", title: `未入库作品 ${index}`, episodeKey: `example-${index}`, episode_title: "第 3 集", season: 1 },
    } })).ok()).toBeTruthy();
  }
  expect((await page.request.post("/api/v1/playback/progress", { headers, data: {
    context, media_key: file.id, position: 6, duration: 15, client_session: clientSession, sequence: 1,
    selection: { mode: "local", work_id: work.id, title: work.title, season: 2, episodeKey: file.id, episode_title: "第 1 集" },
  } })).ok()).toBeTruthy();
  await page.goto("/history");
  await expect(page.getByRole("heading", { name: "观看记录", exact: true })).toBeVisible();
  await expect(page.locator(".watch-history-row")).toHaveCount(5);
  const row = page.locator(".watch-history-row").filter({ has: page.getByRole("heading", { name: work.title, exact: true }) });
  await expect(row).toContainText("第 2 季 · 第 1 集");
  await expect(row).toContainText("0:06 / 0:15");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: `test-results/${info.project.name}-history.png`, fullPage: true });
  await page.getByRole("button", { name: "下一页", exact: true }).click();
  await expect(page.locator(".watch-history-row")).toHaveCount(2);
  await page.getByRole("button", { name: "上一页", exact: true }).click();
  await row.getByRole("button", { name: "继续播放", exact: true }).click();
  await expect(page.getByLabel("季", { exact: true })).toHaveValue("2");
  const video = page.locator(".video-player video");
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThanOrEqual(6);
  await video.evaluate((v: HTMLVideoElement) => v.pause());
  await page.getByRole("button", { name: "返回", exact: true }).click();
  await expect(page).toHaveURL(/\/history$/);
  await row.getByRole("button", { name: `清除 ${work.title} 的观看记录`, exact: true }).click();
  await expect(row).toHaveCount(0);
  expect(await (await page.request.get(`/api/v1/playback/progress?context=${encodeURIComponent(context)}`)).json()).toBeNull();
  await page.goto(`/watch?work=${work.id}&title=${encodeURIComponent(work.title)}`);
  await expect(page.getByLabel("季", { exact: true })).toHaveValue("1");
  await page.getByLabel("季", { exact: true }).selectOption("2");
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.readyState)).toBeGreaterThan(1);
  expect(await video.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeLessThan(5);
  await video.evaluate((v: HTMLVideoElement) => v.pause());
  await page.goto("/history");
  await page.getByRole("button", { name: "清除全部", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "清除观看记录", exact: true });
  await dialog.getByRole("button", { name: "取消", exact: true }).click();
  await expect(page.locator(".watch-history-row").first()).toBeVisible();
  await page.getByRole("button", { name: "清除全部", exact: true }).click();
  await dialog.getByRole("button", { name: "清除", exact: true }).click();
  await expect(page.getByRole("heading", { name: "暂无观看记录", exact: true })).toBeVisible();
  expect((await (await page.request.get(`/api/v1/works/${work.id}`)).json()).files).toHaveLength(2);
});
