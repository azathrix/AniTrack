import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

test("季度上下文、直接编辑备注与收起设置的补全流程", async ({ page }, info) => {
  await authenticate(page);
  const scope = `design-${info.project.name}-${Date.now()}`, headers = { "X-Anitrick-Request": "1" };
  const fixture = await (await page.request.post(`/fixtures/website/${scope}`)).json();
  const rules = await (await page.request.get("/api/v1/rules")).json();
  const rule = rules.find((item: any) => item.name === fixture.source), external_id = `78${Date.now()}`;
  expect((await page.request.post("/api/v1/metadata/import", { headers, data: {
    provider: "bangumi", external_id, work_id: fixture.work_id, season: 2, library_id: fixture.library_id,
  } })).ok()).toBe(true);
  for (const season of [1, 2]) expect((await page.request.put(`/api/v1/works/${fixture.work_id}/website-sources`, {
    headers, data: { work_id: fixture.work_id, library_id: fixture.library_id, rule_id: rule.id,
      source: `http://127.0.0.1:8099/fixtures/site-show/${scope}`, season, label: `第${season}季来源` },
  })).ok()).toBe(true);
  await page.route("**/api/v1/discover?*", route => route.fulfill({ json: [{ provider: "bangumi", kind: "tv", external_id,
    work_id: fixture.work_id, title: fixture.title, group_matches: [{ work_id: fixture.work_id, exact: true, season: 2 }] }] }));
  await page.goto("/discover");
  await expect(page.getByText("本季已录入", { exact: true })).toBeVisible();
  await page.locator(".work-cover").click();
  const detail = page.getByRole("dialog", { name: "作品详情", exact: true });
  await expect(detail.getByRole("button", { name: "第 2 季", exact: true })).toHaveAttribute("aria-pressed", "true");
  await detail.getByRole("button", { name: "来源管理", exact: true }).click();
  const sourceRow = detail.locator(".work-source-row");
  await expect(sourceRow).toHaveCount(1);
  await expect(sourceRow).toContainText("第2季来源");
  let chapters = 0;
  page.on("request", request => { if (request.url().includes(`/rules/${rule.id}/chapters?`)) chapters++; });
  await sourceRow.getByRole("button", { name: "更多", exact: true }).click();
  await sourceRow.getByRole("menuitem", { name: "编辑备注", exact: true }).click();
  await sourceRow.getByLabel("来源备注", { exact: true }).fill("第二季 · 简体");
  await sourceRow.getByRole("button", { name: "保存备注", exact: true }).click();
  await expect(sourceRow).toContainText("第二季 · 简体");
  expect(chapters).toBe(0);
  await sourceRow.getByRole("button", { name: "补全", exact: true }).click();
  const completion = page.getByRole("dialog", { name: "补全资源", exact: true });
  await expect(completion.getByLabel("当前补全目标", { exact: true })).toContainText("第 2 季");
  await expect(completion.getByLabel("关联作品", { exact: true })).toHaveCount(0);
  await expect(completion.getByRole("button", { name: "下载所选 2 集", exact: true })).toBeEnabled();
  await completion.getByRole("button", { name: "调整", exact: true }).click();
  await completion.getByLabel("对应本地集号", { exact: true }).fill("13");
  await expect(completion.getByRole("button", { name: "下载所选 2 集", exact: true })).toBeDisabled();
  await expect(completion.getByText("1 → 13　·　2 → 14　·　3 → 15", { exact: true })).toBeVisible();
  await completion.getByRole("button", { name: "应用对应", exact: true }).click();
  await completion.getByRole("button", { name: "编辑集号", exact: true }).click();
  await expect(completion.getByLabel("目标集号 第1集", { exact: true })).toHaveValue("13");
  await completion.getByRole("button", { name: "收起设置", exact: true }).click();
  await completion.getByRole("checkbox", { name: "下载 第2集", exact: true }).uncheck();
  await expect(completion.getByRole("button", { name: "下载所选 1 集", exact: true })).toBeEnabled();
  if (info.project.name === "mobile") {
    const bounds = await completion.boundingBox();
    expect(bounds?.y).toBe(0); expect(bounds?.height).toBe(844);
    if (await page.locator(".toast").isVisible()) {
      const toast = await page.locator(".toast").boundingBox(), footer = await completion.locator(".source-import-footer").boundingBox();
      expect(toast!.y + toast!.height).toBeLessThanOrEqual(footer!.y);
    }
  }
  await page.screenshot({ path: `test-results/${info.project.name}-source-design.png` });
  await completion.getByRole("button", { name: "下载所选 1 集", exact: true }).click();
  await expect(completion).toHaveCount(0);
  await expect(detail).toBeVisible();
  await expect(detail.getByRole("button", { name: "第 2 季", exact: true })).toHaveAttribute("aria-pressed", "true");
  const tasks = await (await page.request.get("/api/v1/downloads")).json();
  expect(tasks.filter((item: any) => item.work_id === fixture.work_id).map((item: any) => [item.season, item.episode])).toEqual([[2, 13]]);
});

test("换源按本地集号定位，缺少对应集时等待用户选择", async ({ page }, info) => {
  await authenticate(page);
  const scope = `switch-${info.project.name}-${Date.now()}`, headers = { "X-Anitrick-Request": "1" };
  const fixture = await (await page.request.post(`/fixtures/vod-library/${scope}`)).json();
  const work = await (await page.request.post("/api/v1/metadata/import", { headers, data: {
    provider: "bangumi", external_id: `79${Date.now()}`, season: 1, library_id: fixture.libraries.tv, allow_new: true,
  } })).json();
  for (const [id, offset, mappings] of [[1, 12, {}], [3, 0, { "1": 14, "2": 13 }], [5, 0, {}]] as const) {
    expect((await page.request.put(`/api/v1/works/${work.id}/website-sources`, { headers, data: {
      work_id: work.id, library_id: fixture.libraries.tv, rule_id: fixture.rule_id,
      source: `http://127.0.0.1:8099/fixtures/vod/library-${scope}?ids=${id}`, season: 1, episode_offset: offset, mappings,
    } })).ok()).toBe(true);
  }
  const resolved: any[] = [];
  await page.route("**/api/v1/playback/resolve", route => {
    resolved.push(route.request().postDataJSON());
    return route.fulfill({ json: { url: "/fixtures/missing-video.mp4", type: "auto" } });
  });
  await page.goto(`/watch?work=${work.id}`);
  await page.getByRole("button", { name: "第02集", exact: true }).click();
  await expect.poll(() => resolved.at(-1)?.episode_url.endsWith("-1-2")).toBe(true);
  await expect(page.getByRole("button", { name: "下一集", exact: true })).toBeDisabled();
  await page.getByRole("button", { name: "上一集", exact: true }).click();
  await expect.poll(() => resolved.at(-1)?.episode_url.endsWith("-1-1")).toBe(true);
  await page.getByRole("button", { name: "下一集", exact: true }).click();
  await expect.poll(() => resolved.at(-1)?.episode_url.endsWith("-1-2")).toBe(true);
  await page.getByLabel("已录入来源", { exact: true }).selectOption("1");
  await expect(page.getByRole("button", { name: "第01集", exact: true })).toHaveAttribute("aria-current", "true");
  await expect.poll(() => resolved.at(-1)?.source.endsWith("ids=3") && resolved.at(-1)?.episode_url.endsWith("-3-1")).toBe(true);
  const before = resolved.length;
  await page.getByLabel("已录入来源", { exact: true }).selectOption("2");
  await expect(page.getByText("无法定位第 1 季第 14 集，请选择剧集", { exact: true })).toBeVisible();
  await expect(page.locator('.playback-episodes [aria-current="true"]')).toHaveCount(0);
  expect(resolved).toHaveLength(before);
  await page.getByRole("button", { name: "第02集", exact: true }).click();
  await expect.poll(() => resolved.at(-1)?.source.endsWith("ids=5") && resolved.at(-1)?.episode_url.endsWith("-5-2")).toBe(true);
});
