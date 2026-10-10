import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

test("三百集按作品和季全选、半选、折叠且排除已归档", async ({ page }, info) => {
  await authenticate(page);
  const result = await page.request.post(
    `/fixtures/review-groups/${info.project.name}`,
  );
  expect(result.ok()).toBe(true);
  const { title } = await result.json();
  await page.goto("/organize");
  const work = page.getByRole("region", { name: `作品 ${title}`, exact: true });
  await expect(work).toContainText("302 个待处理文件");
  const workSelect = work.getByRole("checkbox", {
    name: `全选作品 ${title}`,
    exact: true,
  });
  const firstSeason = work.getByRole("checkbox", {
    name: `全选 ${title} · 第 1 季`,
    exact: true,
  });
  const secondSeason = work.getByRole("checkbox", {
    name: `全选 ${title} · 第 2 季`,
    exact: true,
  });
  await expect(
    work
      .getByRole("region", { name: `${title} · 第 1 季`, exact: true })
      .locator("tbody tr"),
  ).toHaveCount(0);
  await expect(work.getByText("第 3 季", { exact: true })).toHaveCount(0);
  await firstSeason.check();
  await expect(
    page.getByRole("checkbox", { name: "已选择 150 个文件", exact: true }),
  ).toBeVisible();
  await expect(workSelect).toHaveJSProperty("indeterminate", true);
  await expect(secondSeason).not.toBeChecked();
  await workSelect.check();
  await expect(
    page.getByRole("checkbox", { name: "已选择 302 个文件", exact: true }),
  ).toBeVisible();
  await secondSeason.uncheck();
  await expect(
    page.getByRole("checkbox", { name: "已选择 152 个文件", exact: true }),
  ).toBeVisible();
  const other = page.getByRole("checkbox", {
    name: `全选作品 另一作品-${info.project.name}`,
    exact: true,
  });
  await expect(other).not.toBeChecked();
  await work
    .getByRole("button", { name: `展开 ${title} · 第 2 季`, exact: true })
    .click();
  const season = work.getByRole("region", {
    name: `${title} · 第 2 季`,
    exact: true,
  });
  await expect(season.locator("tbody tr")).toHaveCount(20);
  await season.locator("tbody tr").first().getByRole("checkbox").check();
  await expect(secondSeason).toHaveJSProperty("indeterminate", true);
  await expect(
    page.getByRole("checkbox", { name: "已选择 153 个文件", exact: true }),
  ).toBeVisible();
  await season.getByRole("button", { name: "下一页", exact: true }).click();
  await expect(season.locator("tbody tr")).toHaveCount(20);
  await expect(season.locator("tbody tr").first().getByRole("checkbox")).not.toBeChecked();
  await season.getByRole("button", { name: "上一页", exact: true }).click();
  await expect(season.locator("tbody tr").first().getByRole("checkbox")).toBeChecked();
  await work
    .getByRole("button", { name: `收起 ${title} · 第 2 季`, exact: true })
    .click();
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({
    path: `test-results/${info.project.name}-organization-groups.png`,
    fullPage: true,
  });
  await workSelect.check();
  await workSelect.uncheck();
  await expect(
    page.getByRole("checkbox", { name: "已选择 0 个文件", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "预览整理", exact: true }),
  ).toBeDisabled();
  await expect(
    page.getByRole("button", { name: "全部文件", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "已归档", exact: true }),
  ).toHaveCount(0);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth + 1,
    ),
  ).toBe(true);
  await workSelect.check();
  await page.getByRole("button", { name: "预览整理", exact: true }).click();
  const preview = page.getByRole("dialog");
  await expect(preview.locator(".preview-entry")).toHaveCount(10);
  const pagination = preview.getByRole("navigation", { name: "整理预览分页" });
  await pagination.getByRole("button", { name: "下一页" }).click();
  await expect(pagination).toContainText("2 / 31");
  await expect(preview.locator(".preview-entry")).toHaveCount(10);
  await expect(preview.getByRole("button", { name: "确认", exact: true })).toBeInViewport();
  await preview.getByRole("checkbox", { name: "只看冲突" }).check();
  await expect(pagination).toContainText("1 / 31");
  await expect(preview.getByRole("button", { name: "确认", exact: true })).toBeDisabled();
});
