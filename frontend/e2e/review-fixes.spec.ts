import { test, expect, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { authenticate } from "./auth";

async function fixture(page: Page, scope: string) {
  const response = await page.request.post(`/fixtures/playback/${scope}-${randomUUID()}`);
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

async function readyVideo(page: Page) {
  const video = page.locator(".video-player video");
  await expect(video).toBeVisible();
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.readyState)).toBeGreaterThan(1);
  await video.evaluate((v: HTMLVideoElement) => { v.pause(); v.currentTime = 6; });
  return video;
}

for (const failure of ["request", "response"]) test(`播放登记丢失${failure}后自动恢复进度同步`, async ({ page }, info) => {
  await authenticate(page);
  const item = await fixture(page, `${info.project.name}-recovery-${failure}`);
  const context = `anitrick:watch:${item.work_id}`;
  await page.request.post("/api/v1/playback/progress/session", { headers: { "X-Anitrick-Request": "1" },
    data: { context, media_key: "previous", client_session: "previous" } });
  let attempts = 0;
  const names: string[] = [];
  await page.route("**/api/v1/playback/progress/session", async route => {
    names.push(route.request().postDataJSON().client_session);
    if (++attempts === 1) {
      if (failure === "response") await route.fetch();
      return route.abort("failed");
    }
    return route.continue();
  });
  await page.goto(`/watch?work=${item.work_id}&title=${encodeURIComponent(item.title)}`);
  await readyVideo(page);
  await expect.poll(() => attempts).toBeGreaterThanOrEqual(2);
  const url = `/api/v1/playback/progress?context=${encodeURIComponent(context)}`;
  await expect.poll(async () => (await (await page.request.get(url)).json())?.position).toBeGreaterThanOrEqual(6);
  expect(new Set(names).size).toBe(1);
  await page.reload();
  const video = page.locator(".video-player video");
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThanOrEqual(6);
});

test("旧播放器恢复登记不能抢占新会话，播放页停止导航轮询", async ({ page }, info) => {
  await authenticate(page);
  const item = await fixture(page, `${info.project.name}-recovery-stale`);
  const context = `anitrick:watch:${item.work_id}`;
  let allow = false, rejected = false, summaries = 0;
  page.on("request", request => { if (new URL(request.url()).pathname === "/api/v1/summary") summaries++; });
  await page.route("**/api/v1/playback/progress/session", async route => {
    if (!allow) return route.abort("failed");
    const response = await route.fetch();
    rejected = (await response.json()).accepted === false;
    return route.fulfill({ response });
  });
  await page.goto(`/watch?work=${item.work_id}&title=${encodeURIComponent(item.title)}`);
  await readyVideo(page);
  const headers = { "X-Anitrick-Request": "1" };
  const newer = await (await page.request.post("/api/v1/playback/progress/session", {
    headers, data: { context, media_key: "newer-file", client_session: "newer-player" },
  })).json();
  await page.request.post("/api/v1/playback/progress", { headers, data: { context, media_key: "newer-file",
    client_session: "newer-player", session_id: newer.session_id, sequence: 1, position: 80, duration: 120,
    selection: { mode: "local", episodeKey: "newer-file" } } });
  allow = true;
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect.poll(() => rejected).toBe(true);
  const saved = await (await page.request.get(`/api/v1/playback/progress?context=${encodeURIComponent(context)}`)).json();
  expect(saved.position).toBe(80);
  expect(saved.media_key).toBe("newer-file");
  const before = summaries;
  await page.clock.install();
  await page.clock.fastForward(31000);
  expect(summaries).toBe(before);
});

test("播放登记参数错误直接显示，不反复重试", async ({ page }, info) => {
  await authenticate(page);
  const item = await fixture(page, `${info.project.name}-recovery-invalid`);
  let attempts = 0;
  await page.route("**/api/v1/playback/progress/session", route => {
    attempts++;
    return route.fulfill({ status: 400, json: { detail: "播放会话参数无效" } });
  });
  await page.goto(`/watch?work=${item.work_id}`);
  await readyVideo(page);
  await expect(page.getByRole("alert")).toContainText("播放会话参数无效");
  await page.clock.install();
  await page.clock.fastForward(31000);
  expect(attempts).toBe(1);
});

test("媒体库服务端分页、筛选重置页码和静止时降低轮询", async ({ page }, info) => {
  const rows = Array.from({ length: 53 }, (_, index) => ({
    id: String(index), title: `作品 ${index + 1}`, kind: "tv", confirmed: index % 2 === 0,
    file_count: 1, total: 0, library_id: index < 30 ? "a" : "b",
  }));
  let requests = 0;
  await page.route("**/api/v1/**", route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/auth/status")) return route.fulfill({ json: { initialized: true, authenticated: true } });
    if (url.pathname.endsWith("/libraries")) return route.fulfill({ json: [{ id: "a", name: "第一库" }, { id: "b", name: "第二库" }] });
    if (url.pathname.endsWith("/works")) {
      requests++;
      const filtered = rows.filter(row => (!url.searchParams.get("library_id") || row.library_id === url.searchParams.get("library_id"))
        && (url.searchParams.get("status") !== "unmatched" || !row.confirmed));
      const current = Math.min(Number(url.searchParams.get("page")), Math.max(1, Math.ceil(filtered.length / 24)));
      return route.fulfill({ json: { items: filtered.slice((current - 1) * 24, current * 24),
        total: filtered.length, page: current, page_size: 24, updating: false } });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto("/");
  await expect(page.locator(".work-card")).toHaveCount(24);
  await expect(page.getByRole("tab", { name: /全部作品/ })).toContainText("53");
  await page.getByRole("button", { name: "下一页" }).click();
  await expect(page.getByRole("heading", { name: "作品 25", exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "作品 25", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "下一页" }).click();
  await expect(page.locator(".work-card")).toHaveCount(5);
  await page.screenshot({ path: `test-results/${info.project.name}-library-paging.png`, fullPage: true });
  await page.getByRole("tab", { name: "第二库" }).click();
  await expect(page).not.toHaveURL(/[?&]page=/);
  await expect(page.locator(".work-card")).toHaveCount(23);
  await page.getByRole("combobox", { name: "媒体状态" }).selectOption("unmatched");
  await expect(page.locator(".work-card")).toHaveCount(11);
  const before = requests;
  await page.clock.install();
  await page.clock.fastForward(11000);
  expect(requests).toBe(before);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
});
