import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

test("连续播放沿用作品设置，异常处理可筛选", async ({ page }, info) => {
  await authenticate(page);
  const fixture = await (
    await page.request.post("/fixtures/playback/auto-" + info.project.name)
  ).json();
  await page.route(
    "**/api/v1/works/" + fixture.work_id + "?compact=true",
    async (route) => {
      const res = await route.fetch();
      const data = await res.json();
      data.files.sort(
        (a: { season: number }, b: { season: number }) => a.season - b.season,
      );
      Object.assign(data.files[1], { season: 1, episode: 2 });
      await route.fulfill({ response: res, json: data });
    },
  );
  await page.goto("/watch?work=" + fixture.work_id);
  const video = page.locator(".video-player video");
  await expect
    .poll(() => video.evaluate((v: HTMLVideoElement) => v.readyState))
    .toBeGreaterThan(1);
  await page.getByLabel(/跳过片头/).fill("3");
  await page.getByLabel(/跳过片尾/).fill("2");
  await video.evaluate((v: HTMLVideoElement) => {
    v.muted = true;
    v.playbackRate = 1.5;
    v.currentTime = 13.5;
  });
  await expect(
    page.locator('.playback-episodes [aria-current="true"]'),
  ).toHaveText("第 2 集");
  await expect
    .poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime))
    .toBeGreaterThanOrEqual(3);
  await expect
    .poll(() => video.evaluate((v: HTMLVideoElement) => v.playbackRate))
    .toBe(1.5);
  await page.goto("/");
  await expect(
    page.locator(".library-shelf").filter({ hasText: "最近更新" }),
  ).toContainText(fixture.title);
  await page.goto("/attention");
  await expect(page.getByRole("heading", { name: "异常处理" })).toBeVisible();
  await page.locator(".tabs").getByText("超分", { exact: true }).click();
  await expect(page.locator(".tabs .active")).toHaveText("超分");
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth + 1,
    ),
  ).toBeTruthy();
});
