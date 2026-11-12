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
  await expect(card.getByText("同作品已录入 · 待关联", { exact: true })).toBeVisible();
  await card.locator(".poster-actions-wrap").hover();
  await card.getByRole("button", { name: "关联已有作品", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "匹配", exact: true });
  await expect(dialog.getByLabel("所属作品", { exact: true })).toHaveValue(fixture.work_id);
  await expect(dialog.getByRole("button", { name: "确认匹配", exact: true })).toBeDisabled();
  await dialog.getByLabel("目标季", { exact: true }).fill("2");
  await dialog.getByRole("button", { name: "确认匹配", exact: true }).click();
  const detail = page.getByRole("dialog", { name: "作品详情", exact: true });
  await expect(detail.getByRole("heading", { name: fixture.title, exact: true })).toBeVisible();
  await expect(detail.locator(".season-identities")).toContainText("第一季");
  await expect(detail.locator(".season-identities")).not.toContainText(fixture.first);
  await detail.getByRole("button", { name: "第 2 季", exact: true }).click();
  await expect(detail.locator(".season-identities")).toContainText("星河日记 第二季");
  await expect(detail.locator(".season-identities")).toContainText("本地第 1–2 集");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await page.screenshot({ path: `test-results/${info.project.name}-season-identities.png` });
  await detail.getByRole("button", { name: "元数据", exact: true }).click();
  await expect(detail.getByRole("row").filter({ hasText: "第 1 季" }).first()).toContainText(fixture.first);
  await expect(detail.getByRole("row").filter({ hasText: "第 1 季" }).first()).toContainText(`774${fixture.suffix}1`);
  await expect(detail.getByRole("row").filter({ hasText: "第 2 季" }).first()).toContainText(fixture.second);
  await expect(detail.getByRole("row").filter({ hasText: "第 2 季" }).first()).toContainText(`774${fixture.suffix}2`);
  const after = await (await page.request.get("/api/v1/works")).json();
  expect(after.length).toBe(before.length);
  await page.goto("/discover");
  await card.locator(".poster-actions-wrap").hover();
  await expect(card.getByRole("button", { name: "详情", exact: true })).toBeVisible();
  const repeated = await page.request.post("/api/v1/metadata/import", { headers: { "X-Anitrick-Request": "1" },
    data: { provider: "bangumi", external_id: fixture.second, kind: "tv", season: 2 } });
  expect((await repeated.json()).id).toBe(fixture.work_id);
});


test("发现列表不等待关联请求，季度可以追加和替换分部", async ({ page }, info) => {
  await authenticate(page);
  const fixture = await (await page.request.post(`/fixtures/season-identities/${info.project.name}-parts`)).json();
  const candidate = { provider: "bangumi", external_id: fixture.second, kind: "tv", title: "星河日记 第二季", year: 2026 };
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/v1/discover?*", route => route.fulfill({ json: [{ ...candidate, grouping_pending: true, group_matches: [] }] }));
  await page.route("**/api/v1/discover/associations", async route => {
    await pending;
    await route.fulfill({ json: [{ external_id: fixture.second, group_matches: [{ work_id: fixture.work_id, title: fixture.title, exact: false }], grouping_pending: false }] });
  });
  await page.goto("/discover");
  const card = page.locator(".work-card").filter({ hasText: candidate.title });
  await expect(card).toBeVisible();
  await card.locator(".poster-actions-wrap").hover();
  await expect(card.getByRole("button", { name: "录入", exact: true })).toBeVisible();
  release();
  await card.getByRole("button", { name: "关联已有作品", exact: true }).click();
  const match = page.getByRole("dialog", { name: "匹配", exact: true });
  await match.getByLabel("目标季", { exact: true }).fill("1");
  await expect(match.getByLabel("绑定方式", { exact: true })).toHaveValue("");
  await match.getByLabel("集数偏移", { exact: true }).fill("2");
  await match.getByRole("button", { name: "确认匹配", exact: true }).click();
  const detail = page.getByRole("dialog", { name: "作品详情", exact: true });
  await expect(detail.locator(".season-parts strong")).toHaveText(["第一季", "星河日记 第二季"]);
  await expect(detail.locator(".season-identities")).not.toContainText(fixture.second);
  await expect(detail.locator(".season-identities")).toContainText("本地第 3–4 集");
  const work = await (await page.request.get(`/api/v1/works/${fixture.work_id}`)).json();
  expect(work.season_sources["1"].parts.map((p: any) => p.external_id).sort()).toEqual([fixture.first, fixture.second].sort());
  expect(work.episodes.filter((e: any) => e.season === 1).map((e: any) => e.number)).toEqual([1, 3, 4]);
  await detail.getByRole("button", { name: "绑定季度条目", exact: true }).click();
  const binding = page.getByRole("dialog", { name: "绑定季度条目", exact: true });
  const replacement = `${fixture.second}9`;
  await binding.getByLabel("外部 ID", { exact: true }).fill(replacement);
  await binding.getByRole("button", { name: "查找", exact: true }).click();
  await binding.locator(".candidate").first().click();
  await binding.getByLabel("绑定方式", { exact: true }).selectOption(fixture.second);
  await page.screenshot({ path: `test-results/${info.project.name}-season-binding-parts.png` });
  await binding.getByRole("button", { name: "确认匹配", exact: true }).click();
  await expect(binding).toHaveCount(0);
  await detail.getByRole("button", { name: "元数据", exact: true }).click();
  await expect(detail.getByRole("row").filter({ hasText: "第 1 季" }).first()).toContainText(replacement);
  const updated = await (await page.request.get(`/api/v1/works/${fixture.work_id}`)).json();
  expect(updated.season_sources["1"].parts.map((p: any) => p.external_id).sort()).toEqual([fixture.first, replacement].sort());
  expect(updated.season_sources["1"].parts.find((p: any) => p.external_id === replacement).episode_offset).toBe(2);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
});


test("跨来源候选必须确认所属作品", async ({ page }, info) => {
  await authenticate(page);
  const fixture = await (await page.request.post(`/fixtures/season-identities/${info.project.name}-cross`)).json();
  const candidate = { provider: "bangumi", external_id: fixture.second, kind: "tv", title: fixture.title, year: 2026,
    group_matches: [{ work_id: fixture.work_id, title: fixture.title, exact: false, candidate: true, season: 2, reason: "名称及年份相符" }] };
  await page.route("**/api/v1/discover?*", route => route.fulfill({ json: [candidate] }));
  await page.route(`**/api/v1/metadata/bangumi/${fixture.second}?*`, route => route.fulfill({ json: candidate }));
  await page.goto("/discover");
  const card = page.locator(".work-card").filter({ hasText: fixture.title });
  await expect(card.getByText("可能已录入", { exact: true })).toBeVisible();
  await card.locator(".poster-actions-wrap").hover();
  await card.getByRole("button", { name: "确认关联", exact: true }).click();
  const match = page.getByRole("dialog", { name: "匹配", exact: true });
  await expect(match.getByRole("button", { name: "确认匹配", exact: true })).toBeDisabled();
  await match.getByLabel("所属作品", { exact: true }).selectOption(fixture.work_id);
  await match.getByRole("button", { name: "确认匹配", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "作品详情", exact: true }).getByRole("heading", { name: fixture.title, exact: true })).toBeVisible();
});
