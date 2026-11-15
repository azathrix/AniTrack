import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

test("自动重连保留进度并显示暂停取消入口", async ({ page }, info) => {
  await authenticate(page);
  await page.route("**/api/v1/downloads?*", route => route.fulfill({ json: [{
    id: "retry-fixture", title: "重连测试 · 第 1 集", work_id: "retry-work", work_title: "重连测试",
    season: 1, episode: 1, state: "downloading", progress: 0.86, speed: 0, eta: null, error: "",
    actions: ["pause", "cancel"], details: { builtin: true, engine: "http", received_bytes: 86000000,
      total_bytes: 100000000, retry_wait: true, phase: "连接中断，16 秒后重连（4/4）" },
  }] }));
  await page.goto("/downloads");
  const row = page.locator(".download-row").filter({ hasText: "重连测试 · 第 1 集" });
  await expect(row.getByRole("status")).toHaveText("连接中断，16 秒后重连（4/4）");
  await expect(row.locator(".download-numbers")).toContainText("86%");
  await expect(row.getByRole("button", { name: "暂停下载" })).toBeEnabled();
  await row.getByRole("checkbox", { name: "选择 重连测试 · 第 1 集" }).check();
  await expect(page.locator(".selection-bar").getByRole("button", { name: "取消", exact: true })).toBeEnabled();
  await expect(row.locator(".form-error")).toHaveCount(0);
  expect(await row.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
  await page.screenshot({ path: `test-results/${info.project.name}-download-retry.png`, fullPage: true });
});
