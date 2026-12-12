import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

test("失败超分可以取消、单项清理和批量清理", async ({ page }, info) => {
  await authenticate(page);
  let rows = Array.from({ length: 3 }, (_, n) => ({ id: `failed-${n}`, work_id: "work", work_title: "测试番剧", season: 1, name: `第 ${n + 1} 集`, state: "failed", progress: 0, height: 1080, message: "节点处理失败" }));
  const actions: string[] = [];
  await page.route(/\/api\/v1\/upscale\/tasks(?:\?.*)?$/, route => route.fulfill({ json: rows }));
  await page.route("**/api/v1/upscale/tasks/*/*", route => {
    const parts = new URL(route.request().url()).pathname.split("/");
    const action = parts.pop()!, id = parts.pop()!;
    actions.push(`${id}/${action}`);
    rows = action === "cleanup" ? rows.filter(row => row.id !== id) : rows.map(row => row.id === id ? { ...row, state: "cancelled" } : row);
    return route.fulfill({ json: { ok: true } });
  });
  await page.goto("/upscale");
  const first = page.locator(".upscale-task").filter({ hasText: "第 1 集" });
  await expect(first.getByRole("button", { name: "清理", exact: true })).toBeVisible();
  await page.screenshot({ path: `test-results/${info.project.name}-failed-upscale.png`, fullPage: true });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await first.getByRole("button", { name: "取消", exact: true }).click();
  await expect(first).toContainText("已取消");
  await first.getByRole("button", { name: "清理", exact: true }).click();
  await expect(first).toHaveCount(0);
  await page.getByRole("button", { name: "处理失败", exact: true }).click();
  await page.locator(".selection-bar").getByRole("checkbox").check();
  await page.locator(".selection-bar").getByRole("button", { name: "清理", exact: true }).click();
  await expect(page.locator(".upscale-task")).toHaveCount(0);
  expect(actions).toEqual(["failed-0/cancel", "failed-0/cleanup", "failed-1/cleanup", "failed-2/cleanup"]);
  await page.reload();
  await expect(page.locator(".upscale-task")).toHaveCount(0);
});

test("超分设置、按季全选与达到目标的集数跳过", async ({ page }, info) => {
  await authenticate(page);
  const response = await page.request.post(`/fixtures/upscale/${info.project.name}`);
  expect(response.ok()).toBeTruthy();
  const fixture = await response.json();
  await page.goto("/settings?section=upscale");
  await expect(page.getByRole("heading", { name: "AI 超分", exact: true })).toBeVisible();
  await page.getByLabel("台式机节点地址", { exact: true }).fill("http://127.0.0.1:18091");
  await page.getByLabel("节点令牌", { exact: true }).fill("fixture-not-a-real-node-token");
  await page.getByRole("button", { name: "保存设置", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("超分设置已保存");
  await page.route("**/api/v1/discover?*", route => route.fulfill({ json: [{ work_id: fixture.work_id, title: fixture.title, kind: "tv", year: 2026 }] }));
  await page.goto("/discover");
  await page.locator(".work-cover").click();
  await page.getByRole("button", { name: "更多", exact: true }).click();
  await page.getByRole("menuitem", { name: "AI 超分", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "AI 超分", exact: true });
  for (const label of ["作品分辨率", "作品模型"]) {
    await expect.poll(() => dialog.getByLabel(label).evaluate(element => element.clientWidth)).toBeGreaterThan(120);
  }
  await dialog.getByRole("checkbox", { name: "第 1 季", exact: true }).check();
  await expect(dialog.getByRole("button", { name: "确认", exact: true })).toBeEnabled();
  await dialog.getByRole("checkbox", { name: "全选作品中可超分的集数" }).check();
  await expect(dialog.getByRole("button", { name: "确认", exact: true })).toBeEnabled();
  await expect(dialog.locator(".episode input:disabled")).toHaveCount(1);
  await page.screenshot({ path: `test-results/${info.project.name}-upscale.png`, fullPage: true });
  await dialog.getByRole("button", { name: "确认", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await page.goto("/upscale");
  await expect(page.locator(".upscale-task").filter({ hasText: fixture.title })).toHaveCount(0);
  await expect(page.locator(".upscale-task")).toHaveCount(info.project.name === "desktop" ? 3 : 6);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
});
