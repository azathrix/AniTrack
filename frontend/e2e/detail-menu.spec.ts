import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

test("详情更多菜单支持键盘、关闭和三个操作", async ({ page }, info) => {
  await authenticate(page);
  const response = await page.request.post(`/fixtures/upscale/${info.project.name}`);
  expect(response.ok()).toBeTruthy();
  const fixture = await response.json();
  await page.route("**/api/v1/discover?*", route => route.fulfill({ json: [{ external_id: "menu", work_id: fixture.work_id, title: fixture.title }] }));
  await page.goto("/discover");
  await page.locator(".work-cover").click();
  const detail = page.getByRole("dialog", { name: "作品详情", exact: true });
  const more = detail.getByRole("button", { name: "更多", exact: true });
  await expect(detail.locator(".detail-actions > button")).toHaveText(["播放", "补全资源", "追番"]);
  await more.focus();
  await page.keyboard.press("ArrowDown");
  await expect(page.getByRole("menuitem", { name: "匹配", exact: true })).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(page.getByRole("menuitem", { name: "AI 超分", exact: true })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(detail).toBeVisible();
  await expect(more).toBeFocused();
  await more.click();
  await detail.getByRole("heading", { name: fixture.title, exact: true }).click();
  await expect(page.getByRole("menu")).toHaveCount(0);
  for (const label of ["匹配", "AI 超分", "整理"]) {
    await more.click();
    await expect(page.getByRole("menuitem")).toHaveCount(3);
    if (label === "匹配") await page.screenshot({ path: `test-results/${info.project.name}-detail-menu.png`, fullPage: true });
    await page.getByRole("menuitem", { name: label, exact: true }).click();
    await expect(page.getByRole("menu")).toHaveCount(0);
    const modal = page.getByRole("dialog", { name: label, exact: true });
    await expect(modal).toBeVisible();
    await modal.getByRole("button", { name: "关闭", exact: true }).click();
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
});
