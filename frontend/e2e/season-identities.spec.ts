import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

test("续季关联已有作品，各季 ID 独立显示且重复录入复用作品", async ({ page }, info) => {
  await authenticate(page);
  const fixture = await (await page.request.post(`/fixtures/season-identities/${info.project.name}`)).json();
  const candidate = { provider: "bangumi", external_id: fixture.second, kind: "tv", title: "星河日记 第二季", year: 2026 };
  const before = await (await page.request.get("/api/v1/works")).json();
  await page.route("**/api/v1/discover?*", async route => {
    const work = await (await page.request.get(`/api/v1/works/${fixture.work_id}`)).json();
    const bound = work.seasons.some((s: any) => s.external_ids.bangumi === fixture.second);
    await route.fulfill({ json: [{ ...candidate, work_id: bound ? fixture.work_id : null,
      group_matches: [{ work_id: fixture.work_id, title: fixture.title, exact: bound, season: bound ? 2 : null }] }] });
  });
  await page.goto("/discover");
  const card = page.locator(".work-card").filter({ hasText: candidate.title });
  await expect(card.getByText("作品已录入", { exact: true })).toBeVisible();
  await card.locator(".poster-actions-wrap").hover();
  await card.getByRole("button", { name: "关联已有作品", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "匹配", exact: true });
  await expect(dialog.getByLabel("所属作品", { exact: true })).toHaveValue(fixture.work_id);
  await expect(dialog.getByRole("button", { name: "确认匹配", exact: true })).toBeDisabled();
  await dialog.getByLabel("目标季", { exact: true }).fill("2");
  await dialog.getByRole("button", { name: "确认匹配", exact: true }).click();
  const detail = page.getByRole("dialog", { name: "作品详情", exact: true });
  await expect(detail.getByRole("heading", { name: fixture.title, exact: true })).toBeVisible();
  await expect(detail.locator(".season-identities")).toContainText(`BANGUMI 季度 ${fixture.first}`);
  await expect(detail.locator(".season-identities")).toContainText(`TMDB 季度 774${fixture.suffix}1`);
  await detail.getByRole("button", { name: "第 2 季", exact: true }).click();
  await expect(detail.locator(".season-identities")).toContainText(`BANGUMI 季度 ${fixture.second}`);
  await expect(detail.locator(".season-identities")).toContainText(`TMDB 季度 774${fixture.suffix}2`);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await page.screenshot({ path: `test-results/${info.project.name}-season-identities.png` });
  await detail.getByRole("button", { name: "元数据", exact: true }).click();
  await expect(detail.getByRole("row").filter({ hasText: "第 1 季" }).first()).toContainText(fixture.first);
  await expect(detail.getByRole("row").filter({ hasText: "第 2 季" }).first()).toContainText(fixture.second);
  const after = await (await page.request.get("/api/v1/works")).json();
  expect(after.length).toBe(before.length);
  await page.goto("/discover");
  await card.locator(".poster-actions-wrap").hover();
  await expect(card.getByRole("button", { name: "详情", exact: true })).toBeVisible();
  const repeated = await page.request.post("/api/v1/metadata/import", { headers: { "X-Anitrick-Request": "1" },
    data: { provider: "bangumi", external_id: fixture.second, kind: "tv", season: 2 } });
  expect((await repeated.json()).id).toBe(fixture.work_id);
});
