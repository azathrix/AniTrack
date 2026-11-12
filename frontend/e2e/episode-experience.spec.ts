import { test, expect, type Page } from "@playwright/test";
import { authenticate } from "./auth";

async function prepare(page: Page, scope: string) {
  await authenticate(page);
  const response = await page.request.post(`/fixtures/episode-actions/${scope}`);
  expect(response.ok()).toBe(true);
  const fixture = await response.json();
  await page.route("**/api/v1/discover?*", route => route.fulfill({ json: [{ external_id: scope, work_id: fixture.work_id, title: fixture.title, kind: "tv" }] }));
  await page.goto("/discover");
  await page.locator(".work-cover").click();
  return fixture;
}

test("单集入口准确定位，分季文件数量与空状态一致", async ({ page }, info) => {
  const fixture = await prepare(page, `actions-${info.project.name}-${Date.now()}`);
  const detail = page.getByRole("dialog", { name: "作品详情", exact: true });
  await detail.locator(".episode-missing").filter({ hasText: "第2集" }).click();
  const completion = page.getByRole("dialog", { name: "补全资源", exact: true });
  await expect(completion.getByRole("button", { name: "下载所选 1 集", exact: true })).toBeEnabled();
  await expect(completion.getByLabel("下载 第2集", { exact: true })).toBeChecked();
  await expect(completion.getByLabel("下载 第4集", { exact: true })).not.toBeChecked();
  await expect(completion.locator('input[type="number"]')).toHaveCount(0);
  await expect(completion.getByText("预告", { exact: true })).toHaveCount(0);
  await page.screenshot({ path: `test-results/${info.project.name}-compact-completion.png` });
  await completion.getByRole("button", { name: "全部", exact: true }).click();
  await expect(completion.getByLabel("下载 预告", { exact: true })).toBeDisabled();
  await expect(completion.getByLabel("下载 第1集", { exact: true })).toBeDisabled();
  await expect(completion.getByRole("button", { name: "下载所选 1 集", exact: true })).toBeEnabled();
  await completion.getByRole("button", { name: "关闭", exact: true }).click();
  await detail.getByRole("button", { name: "文件 1", exact: true }).click();
  await expect(detail.getByRole("cell", { name: /episode-1.mkv/ })).toBeVisible();
  await detail.getByLabel("文件范围").selectOption("all");
  await expect(detail.getByRole("button", { name: "文件 2", exact: true })).toBeVisible();
  await expect(detail.getByRole("cell", { name: /unclassified.mkv/ })).toBeVisible();
  await detail.getByRole("button", { name: "第 2 季", exact: true }).click();
  await expect(detail.getByRole("button", { name: "文件 0", exact: true })).toBeVisible();
  await expect(detail.getByText("本季暂无文件", { exact: true })).toBeVisible();
  await detail.getByRole("button", { name: "第 3 季", exact: true }).click();
  await detail.getByRole("button", { name: "剧集", exact: true }).click();
  await expect(detail.getByText("本季暂无分集", { exact: true })).toBeVisible();
  await detail.getByRole("button", { name: "第 1 季", exact: true }).click();
  await page.route(`**/api/v1/downloads/${fixture.task_id}`, async route => {
    const response = await route.fetch(), task = await response.json();
    await route.fulfill({ response, json: { ...task, downloader_id: "fixture", remote_id: "third" } });
  });
  await page.route("**/api/v1/downloaders/fixture/tasks/third/files", route => route.fulfill({ json: [{ index: 0, name: "第3集.mkv", size: 1024, selected: true, progress: 0 }] }));
  await detail.locator(".episode-downloading").click();
  await expect(page).toHaveURL(/\/downloads/);
  await expect(page.getByRole("dialog", { name: "下载详情", exact: true }).getByRole("heading", { name: "第三集下载任务" })).toBeVisible();
  await expect(page.getByRole("dialog", { name: "下载详情", exact: true }).getByText("第3集.mkv", { exact: true })).toBeVisible();
  await page.goto("/discover");
  await page.locator(".work-cover").click();
  await detail.locator(".episode-collected").click();
  await expect(page).toHaveURL(new RegExp(`work=${fixture.work_id}.*season=1.*episode=1`));
  await expect(page.locator('.playback-episodes [aria-current="true"]')).toHaveText("第 1 集");
  await expect(page.locator(".video-player video")).toHaveAttribute("src", new RegExp(`/playback/files/${fixture.file_id}$`));
});

test("映射草稿按季度和来源隔离，可撤销并在保存后清除", async ({ page }, info) => {
  const scope = `draft-${info.project.name}-${Date.now()}`;
  const fixture = await prepare(page, scope);
  expect((await page.request.post(`/fixtures/website/${scope}-alternate`)).ok()).toBe(true);
  expect((await page.request.put(`/api/v1/works/${fixture.work_id}/website-sources`, { headers: { "X-Anitrick-Request": "1" }, data: {
    work_id: fixture.work_id, library_id: fixture.library_id, rule_id: fixture.rule_id,
    source: `http://127.0.0.1:8099/fixtures/site-show/${scope}-alternate`, season: 1, label: "备用来源",
  } })).ok()).toBe(true);
  await page.reload();
  await page.locator(".work-cover").click();
  const detail = page.getByRole("dialog", { name: "作品详情", exact: true });
  const completion = page.getByRole("dialog", { name: "补全资源", exact: true });
  await detail.getByRole("button", { name: "补全资源", exact: true }).click();
  await completion.getByLabel("已录入来源", { exact: true }).selectOption("0");
  await completion.getByRole("button", { name: "编辑集号", exact: true }).click();
  await completion.getByLabel("目标集号 第2集", { exact: true }).fill("12");
  await completion.getByLabel("目标集号 第2集", { exact: true }).press("Enter");
  await expect(completion.getByText("修改已应用，未保存", { exact: true })).toBeVisible();
  await completion.getByLabel("已录入来源", { exact: true }).selectOption("1");
  await completion.getByRole("button", { name: "编辑集号", exact: true }).click();
  await expect(completion.getByLabel("目标集号 第2集", { exact: true })).toHaveValue("2");
  await completion.getByLabel("已录入来源", { exact: true }).selectOption("0");
  await completion.getByRole("button", { name: "编辑集号", exact: true }).click();
  await expect(completion.getByLabel("目标集号 第2集", { exact: true })).toHaveValue("12");
  await completion.getByRole("button", { name: "关闭", exact: true }).click();
  const stored = await (await page.request.get(`/api/v1/works/${fixture.work_id}`)).json();
  expect(stored.website_sources.every((source: any) => Object.keys(source.mappings).length === 0)).toBe(true);
  await detail.getByRole("button", { name: "第 2 季", exact: true }).click();
  await detail.getByRole("button", { name: "补全资源", exact: true }).click();
  await completion.getByRole("button", { name: "编辑集号", exact: true }).click();
  await expect(completion.getByLabel("目标集号 第2集", { exact: true })).toHaveValue("2");
  await expect(completion.getByText("修改已应用，未保存", { exact: true })).toHaveCount(0);
  await completion.getByRole("button", { name: "关闭", exact: true }).click();
  await detail.getByRole("button", { name: "第 1 季", exact: true }).click();
  await detail.getByRole("button", { name: "补全资源", exact: true }).click();
  await completion.getByLabel("已录入来源", { exact: true }).selectOption("0");
  await completion.getByRole("button", { name: "编辑集号", exact: true }).click();
  await expect(completion.getByLabel("目标集号 第2集", { exact: true })).toHaveValue("12");
  await completion.getByRole("button", { name: "撤销修改", exact: true }).click();
  await expect(completion.getByLabel("目标集号 第2集", { exact: true })).toHaveValue("2");
  await completion.getByLabel("目标集号 第2集", { exact: true }).fill("13");
  await completion.getByLabel("目标集号 第2集", { exact: true }).press("Enter");
  let release!: () => void;
  const saving = new Promise<void>(resolve => { release = resolve; });
  await page.route(`**/api/v1/works/${fixture.work_id}/website-sources`, async route => {
    const response = await route.fetch();
    await saving;
    await route.fulfill({ response });
  }, { times: 1 });
  await completion.getByRole("button", { name: "保存来源", exact: true }).click();
  await expect.poll(async () => (await (await page.request.get(`/api/v1/works/${fixture.work_id}`)).json()).website_bindings["1"].mappings["2"]).toBe(13);
  await completion.getByLabel("目标集号 第2集", { exact: true }).fill("14");
  await completion.getByLabel("目标集号 第2集", { exact: true }).press("Enter");
  await expect(completion.getByLabel("目标集号 第2集", { exact: true })).toHaveValue("14");
  release();
  await expect(page.getByText("来源已保存", { exact: true })).toBeVisible();
  await expect(completion.getByLabel("目标集号 第2集", { exact: true })).toHaveValue("14");
  await expect(completion.getByText("修改已应用，未保存", { exact: true })).toBeVisible();
  await completion.getByRole("button", { name: "撤销修改", exact: true }).click();
  await expect(completion.getByLabel("目标集号 第2集", { exact: true })).toHaveValue("13");
  await expect(completion.getByText("修改已应用，未保存", { exact: true })).toHaveCount(0);
  expect(await page.evaluate(() => Object.keys(sessionStorage).filter(key => key.startsWith("anitrick:completion-draft:")).length)).toBe(0);
  await completion.getByRole("button", { name: "关闭", exact: true }).click();
  await detail.getByRole("button", { name: "补全资源", exact: true }).click();
  await completion.getByRole("button", { name: "编辑集号", exact: true }).click();
  await expect(completion.getByLabel("目标集号 第2集", { exact: true })).toHaveValue("13");
});
