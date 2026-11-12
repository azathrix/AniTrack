import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

test("补全重试、跨页选集和备注修改不打断集号编辑", async ({ page }, info) => {
  await authenticate(page);
  const scope = `editing-${info.project.name}-${Date.now()}`;
  const fixture = await (await page.request.post(`/fixtures/website/${scope}`)).json();
  for (let count = 2; count < 25; count++) await page.request.post(`/fixtures/site-update/${scope}`);
  const rules = await (await page.request.get("/api/v1/rules")).json();
  const rule = rules.find((item: any) => item.name === fixture.source);
  const saved = await page.request.put(`/api/v1/works/${fixture.work_id}/website-sources`, {
    headers: { "X-Anitrick-Request": "1" }, data: { work_id: fixture.work_id, library_id: fixture.library_id,
      rule_id: rule.id, source: `http://127.0.0.1:8099/fixtures/site-show/${scope}`, season: 1, road: 8, label: "原备注" },
  });
  expect(saved.ok()).toBe(true);
  let previews = 0;
  page.on("request", request => { if (request.method() === "POST" && request.url().endsWith("/completion/preview")) previews++; });
  await page.route("**/api/v1/completion/preview", async route => {
    const response = await route.fetch(), data = await response.json();
    // Some sites reuse a playback URL for several episodes; keep their choices distinct.
    const shared = data.entries.find((entry: any) => entry.title === "第1集").url;
    for (const entry of data.entries) if (["第1集", "第2集"].includes(entry.title)) entry.url = shared;
    await route.fulfill({ response, json: data });
  });
  await page.route(`**/api/v1/rules/${rule.id}/chapters?*`, route => route.fulfill({ status: 503, json: { detail: "线路暂不可用" } }), { times: 1 });
  await page.route("**/api/v1/discover?*", route => route.fulfill({ json: [{ external_id: "fixture", work_id: fixture.work_id, title: fixture.title, kind: "tv" }] }));
  await page.goto("/discover");
  await page.locator(".work-cover").click();
  await page.getByRole("dialog").getByRole("button", { name: "补全资源", exact: true }).click();
  const dialog = page.getByRole("dialog").last();
  await expect(dialog.getByText("线路暂不可用", { exact: false })).toBeVisible();
  await dialog.getByRole("button", { name: "重试获取线路", exact: true }).click();
  await expect(dialog.getByLabel("播放线路", { exact: true }).locator("option:checked")).toHaveText("原线路不存在，请重新选择");
  await expect(dialog.getByRole("button", { name: /^下载所选 \d+ [集项]$/ })).toBeDisabled();
  await dialog.getByLabel("播放线路", { exact: true }).selectOption("0");
  await expect(dialog.getByRole("button", { name: "下载所选 25 集", exact: true })).toBeVisible();
  await dialog.getByRole("button", { name: "下一页", exact: true }).click();
  const pagination = dialog.getByRole("navigation", { name: "分页", exact: true });
  await expect(pagination).toContainText("2 / 2");
  const second = dialog.getByRole("checkbox", { name: "下载 第2集", exact: true });
  await second.uncheck();
  const all = dialog.getByRole("checkbox", { name: "全选缺集", exact: true });
  await expect(all).toHaveJSProperty("indeterminate", true);
  await all.click();
  await expect(dialog.getByRole("button", { name: "下载所选 25 集", exact: true })).toBeVisible();
  await all.click();
  await dialog.getByRole("checkbox", { name: "下载 第1集", exact: true }).check();
  const beforeNote = previews;
  await dialog.getByRole("button", { name: "调整", exact: true }).click();
  const note = dialog.getByLabel("来源备注", { exact: true });
  await note.fill("");
  await note.pressSequentially("简体版", { delay: 350 });
  expect(previews).toBe(beforeNote);
  await expect(pagination).toContainText("2 / 2");
  await expect(dialog.getByRole("button", { name: "下载所选 1 集", exact: true })).toBeVisible();

  await dialog.getByRole("button", { name: "编辑集号", exact: true }).click();
  const number = dialog.getByLabel("目标集号 第1集", { exact: true });
  await number.fill("3");
  await number.pressSequentially("1", { delay: 350 });
  await expect(number).toBeFocused();
  expect(previews).toBe(beforeNote);
  await number.press("Enter");
  await expect.poll(() => previews).toBe(beforeNote + 1);
  await expect(number).toHaveValue("31");
  await expect(pagination).toContainText("2 / 2");
  await expect(dialog.getByRole("button", { name: "下载所选 1 集", exact: true })).toBeVisible();
  await expect(second).not.toBeChecked();
  await number.fill("32");
  await number.press("Escape");
  await expect(number).toHaveValue("31");
  await expect(dialog).toBeVisible();
  expect(previews).toBe(beforeNote + 1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await number.scrollIntoViewIfNeeded();
  const fieldBounds = await number.boundingBox(), footerBounds = await dialog.locator(".source-import-footer").boundingBox();
  expect(fieldBounds!.y + fieldBounds!.height).toBeLessThanOrEqual(footerBounds!.y);
  await page.screenshot({ path: `test-results/${info.project.name}-completion-editing.png` });
  await dialog.getByRole("button", { name: /^下载所选 \d+ [集项]$/ }).click();
  await expect(page.getByRole("dialog", { name: "补全资源", exact: true })).toHaveCount(0);
  const work = await (await page.request.get(`/api/v1/works/${fixture.work_id}`)).json();
  expect(work.website_sources[0].label).toBe("简体版");
  const tasks = await (await page.request.get("/api/v1/downloads")).json();
  expect(tasks.filter((item: any) => item.work_id === fixture.work_id).map((item: any) => item.episode)).toEqual([31]);
});

test("同季分部切换来源、保留集数映射并分别管理追番", async ({ page }, info) => {
  test.setTimeout(90000);
  await authenticate(page);
  const scope = `parts-${info.project.name}-${Date.now()}`;
  const fixture = await (await page.request.post(`/fixtures/vod-library/${scope}`)).json();
  const headers = { "X-Anitrick-Request": "1" };
  const first = `75${Date.now()}`, second = `${first}1`;
  const imported = await page.request.post("/api/v1/metadata/import", { headers,
    data: { provider: "bangumi", external_id: first, season: 1, library_id: fixture.libraries.tv, allow_new: true } });
  expect(imported.ok()).toBe(true);
  const work = await imported.json();
  for (const [id, external_id, episode_offset] of [[1, first, 0], [3, second, 12]] as const) {
    const collected = await page.request.post("/api/v1/resources/collect", { headers, data: {
      work_id: work.id, library_id: fixture.libraries.tv, rule_id: fixture.rule_id,
      source: `http://127.0.0.1:8099/fixtures/vod/library-${scope}?ids=${id}`,
      provider: "bangumi", external_id, kind: "tv", season: 1, episode_offset, source_title: id === 1 ? "上半部" : "下半部",
    } });
    expect(collected.ok()).toBe(true);
  }
  // Playback and its download dialog must restore the selected part, not the last saved source of the season.
  await page.goto(`/watch?work=${work.id}`);
  const picker = page.getByLabel("已录入来源", { exact: true });
  await expect(picker.locator("option")).toHaveCount(3);
  await picker.selectOption("1");
  await page.getByRole("button", { name: "下载", exact: true }).click();
  const download = page.getByRole("dialog").last();
  await expect(download.getByLabel("关联作品", { exact: true })).toHaveCount(0);
  await download.getByRole("button", { name: "调整", exact: true }).click();
  await expect(download.getByLabel("对应本地集号", { exact: true })).toHaveValue("13");
  await expect(download.getByText("来源第 1 集 → 本地第 13 集", { exact: true })).toBeVisible();
  await download.getByRole("button", { name: "编辑集号", exact: true }).click();
  await expect(download.getByLabel("目标集号 第01集", { exact: true })).toHaveValue("13");
  await download.getByLabel("已录入来源", { exact: true }).selectOption("0");
  await download.getByRole("button", { name: "调整", exact: true }).click();
  await expect(download.getByLabel("对应本地集号", { exact: true })).toHaveValue("1");
  await download.getByRole("button", { name: "编辑集号", exact: true }).click();
  await expect(download.getByLabel("目标集号 第01集", { exact: true })).toHaveValue("1");
  await download.getByLabel("来源备注", { exact: true }).fill("上半部 · 简体");
  await download.getByRole("button", { name: "保存来源", exact: true }).click();
  await expect(page.getByText("来源已保存", { exact: true })).toBeVisible();
  await download.getByRole("button", { name: "关闭", exact: true }).click();

  await page.route("**/api/v1/discover?*", route => route.fulfill({ json: [{
    provider: "bangumi", external_id: first, kind: "tv", title: work.title, work_id: work.id,
    group_matches: [{ work_id: work.id, exact: true, season: 1 }],
  }] }));
  await page.goto("/discover");
  const card = page.locator(".work-card");
  await card.locator(".poster-actions-wrap").hover();
  await card.getByRole("button", { name: "详情", exact: true }).click();
  const detail = page.getByRole("dialog", { name: "作品详情", exact: true });
  await detail.getByRole("button", { name: "追番", exact: true }).click();
  for (const index of [0, 1]) {
    const follow = page.getByRole("dialog").last();
    await follow.getByLabel("已录入来源", { exact: true }).selectOption(String(index));
    await follow.getByRole("button", { name: "编辑集号", exact: true }).click();
    await expect(follow.getByLabel("目标集号 第01集", { exact: true })).toHaveValue(index ? "13" : "1");
    await follow.getByRole("button", { name: "追番", exact: true }).click();
    await expect(page.getByRole("dialog")).toHaveCount(1);
    await detail.getByRole("button", { name: "已追番", exact: true }).click();
    await expect(detail.getByRole("button", { name: "追番设置", exact: true })).toHaveCount(index + 1);
    if (index === 0) await detail.locator(".work-source-row").filter({ hasText: "下半部" }).getByRole("button", { name: "追番", exact: true }).click();
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await page.screenshot({ path: `test-results/${info.project.name}-multipart-follow.png` });
  await detail.locator(".work-source-row").first().getByRole("button", { name: "更多", exact: true }).click();
  await detail.getByRole("menuitem", { name: "取消追番", exact: true }).click();
  await expect(detail.getByRole("button", { name: "追番设置", exact: true })).toHaveCount(1);
  const saved = await (await page.request.get(`/api/v1/works/${work.id}`)).json();
  expect(saved.website_sources).toHaveLength(2);
  expect(saved.subscriptions.filter((item: any) => item.enabled)).toHaveLength(1);
  expect(saved.subscriptions.map((item: any) => item.baseline).sort((a: number, b: number) => a - b)).toEqual([2, 14]);
  expect(saved.website_sources[0].label).toBe("上半部 · 简体");
  await detail.locator(".work-source-row").filter({ hasText: "下半部" }).getByRole("button", { name: "更多", exact: true }).click();
  await detail.getByRole("menuitem", { name: "移除来源", exact: true }).click();
  const remove = page.getByRole("dialog", { name: "移除来源", exact: true });
  await expect(remove.getByText("移除后停止此来源的追番，已下载文件和历史记录保留。")).toBeVisible();
  await remove.getByRole("button", { name: "移除来源", exact: true }).click();
  await expect(detail.locator(".work-source-row")).toHaveCount(1);
  const removed = await (await page.request.get(`/api/v1/works/${work.id}`)).json();
  expect(removed.subscriptions.filter((item: any) => item.enabled)).toHaveLength(0);
  expect(removed.episodes).toHaveLength(saved.episodes.length);
});

test("同页多季保持下载目标，跨作品切换不会修改原追番", async ({ page }, info) => {
  await authenticate(page);
  const scope = `shared-${info.project.name}-${Date.now()}`;
  const fixture = await (await page.request.post(`/fixtures/vod-library/${scope}`)).json();
  const headers = { "X-Anitrick-Request": "1" }, first = `76${Date.now()}`;
  const imported = await page.request.post("/api/v1/metadata/import", { headers,
    data: { provider: "bangumi", external_id: first, season: 1, library_id: fixture.libraries.tv, allow_new: true } });
  expect(imported.ok()).toBe(true);
  const work = await imported.json(), source = `http://127.0.0.1:8099/fixtures/vod/library-${scope}?ids=1`;
  for (const season of [1, 2]) {
    const response = await page.request.post("/api/v1/resources/collect", { headers, data: {
      work_id: work.id, library_id: fixture.libraries.tv, rule_id: fixture.rule_id, source,
      provider: "bangumi", external_id: season === 1 ? first : `${first}1`, kind: "tv", season, source_title: `第 ${season} 季`,
    } });
    expect(response.ok()).toBe(true);
  }
  await page.goto(`/watch?work=${work.id}`);
  await page.getByLabel("已录入来源", { exact: true }).selectOption("0");
  await page.getByRole("button", { name: "下载", exact: true }).click();
  const download = page.getByRole("dialog").last();
  await expect(download.getByLabel("当前补全目标", { exact: true })).toContainText("第 1 季");
  await download.getByRole("button", { name: "关闭", exact: true }).click();
  // A page entered without season context must ask for a season instead of picking the last one.
  await page.goto(`/watch?rule=${fixture.rule_id}&source=${encodeURIComponent(source)}&title=${scope}`);
  await page.getByRole("button", { name: "下载", exact: true }).click();
  await page.getByLabel("选择所属季", { exact: true }).selectOption("1");
  await expect(download.getByLabel("当前补全目标", { exact: true })).toContainText("第 2 季");
  await download.getByRole("button", { name: "关闭", exact: true }).click();

  const other = await (await page.request.post("/api/v1/metadata/import", { headers,
    data: { provider: "bangumi", external_id: `${first}2`, season: 1, library_id: fixture.libraries.tv, allow_new: true } })).json();
  const original = await (await page.request.post("/api/v1/subscriptions", { headers, data: {
    kind: "kazumi", work_id: work.id, library_id: fixture.libraries.tv, season: 1,
    binding: { rule_id: fixture.rule_id, source, road: 0, episode_offset: 0, mappings: {} },
  } })).json();
  const updates: string[] = [];
  page.on("request", request => { if (request.method() === "PUT" && request.url().endsWith(`/subscriptions/${original.id}`)) updates.push(request.url()); });
  await page.route("**/api/v1/discover?*", route => route.fulfill({ json: [{ provider: "bangumi", external_id: first, kind: "tv", title: work.title, work_id: work.id }] }));
  await page.goto("/discover");
  await page.locator(".work-cover").click();
  await page.getByRole("dialog", { name: "作品详情", exact: true }).getByRole("button", { name: "补全资源", exact: true }).click();
  const completion = page.getByRole("dialog").last();
  await completion.getByRole("button", { name: "调整", exact: true }).click();
  await completion.getByLabel("关联作品", { exact: true }).selectOption(other.id);
  await completion.getByLabel("对应本地集号", { exact: true }).fill("8");
  await completion.getByRole("button", { name: "应用对应", exact: true }).click();
  await expect(completion.locator(".form-error")).toContainText("此来源已关联");
  await expect(completion.getByRole("button", { name: "追番", exact: true })).toBeDisabled();
  expect(updates).toHaveLength(0);
  const after = await (await page.request.get(`/api/v1/works/${work.id}`)).json();
  expect(after.subscriptions.find((item: any) => item.id === original.id).binding.episode_offset).toBe(0);
});
