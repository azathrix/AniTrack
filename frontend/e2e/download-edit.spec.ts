import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

test("下载详情显示原始来源，重试后刷新状态", async ({ page }, info) => {
  await authenticate(page);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const source = { name: "测试来源", road: "线路 2", episode: "第24集", is_page: true,
    url: "https://source.example/vodplay/34711-1-23.html", work_url: "https://source.example/voddetail/34711.html" };
  let task = { id: "source-detail", title: "测试作品 · 第24集", state: "failed", progress: 0,
    work_id: "source-work", work_title: "测试作品", season: 1, episode: 24, can_cleanup: true,
    error: "未找到可下载的媒体地址", details: { builtin: true, resource_type: "page" } };
  await page.route(/\/api\/v1\/downloads(?:\?.*)?$/, route => route.fulfill({ json: [task] }));
  await page.route("**/api/v1/downloads/source-detail", route => route.fulfill({ json: { ...task, source_info: source } }));
  await page.route("**/api/v1/downloads/source-detail/action", async route => {
    expect(route.request().postDataJSON()).toEqual({ action: "retry" });
    task = { ...task, state: "queued", error: "", can_cleanup: false };
    await route.fulfill({ json: { id: "retry-job" } });
  });
  await page.goto("/downloads");
  await page.getByRole("button", { name: task.title, exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "下载详情", exact: true });
  await expect(dialog.getByText(source.name, { exact: true })).toBeVisible();
  await expect(dialog.getByText("线路 2 · 第24集", { exact: true })).toBeVisible();
  await expect(dialog.getByRole("link", { name: source.url, exact: true })).toHaveAttribute("href", source.url);
  await expect(dialog.getByRole("link", { name: source.work_url, exact: true })).toHaveAttribute("href", source.work_url);
  await expect(dialog.getByText("暂停后可调整下载文件")).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "清理任务", exact: true })).toBeVisible();
  await page.screenshot({ path: `test-results/${info.project.name}-download-source.png`, fullPage: true });
  expect(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
  await dialog.getByRole("button", { name: "重试", exact: true }).click();
  await expect(dialog.getByText("排队中", { exact: true })).toBeVisible();
  await expect(dialog.getByText("未找到可下载的媒体地址", { exact: true })).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "清理任务", exact: true })).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "重试", exact: true })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("种子目录预选、空选择拦截、取消不创建下载", async ({ page }) => {
  await authenticate(page);
  const before = await (await page.request.get("/api/v1/downloads")).json();
  await page.goto("/downloads");
  await page.getByRole("button", { name: "添加下载", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.locator('input[type="file"]').setInputFiles({ name: "tree.torrent", mimeType: "application/x-bittorrent",
    buffer: Buffer.from("d4:infod5:filesld6:lengthi12e4:pathl6:Season6:01.mkveed6:lengthi8e4:pathl6:Season6:02.mkveed6:lengthi3e4:pathl10:readme.txteee4:name4:Showee") });
  await expect(dialog.locator(".torrent-preview")).toContainText("3 / 3 个");
  await dialog.getByRole("checkbox", { name: "Season", exact: true }).uncheck();
  await expect(dialog.locator(".torrent-preview")).toContainText("1 / 3 个");
  await dialog.getByRole("checkbox", { name: "下载文件 Show/readme.txt", exact: true }).uncheck();
  await expect(dialog.getByRole("button", { name: "开始下载", exact: true })).toBeDisabled();
  await dialog.getByRole("checkbox", { name: "全选种子文件", exact: true }).check();
  await expect(dialog.locator(".torrent-preview")).toContainText("3 / 3 个");
  await dialog.getByRole("button", { name: "取消", exact: true }).click();
  expect((await (await page.request.get("/api/v1/downloads")).json()).map((t: any) => t.id)).toEqual(before.map((t: any) => t.id));
});

test("上传种子要求下载器，旧失败任务保留种子并修改重试", async ({ page }, info) => {
  await authenticate(page);
  await page.goto("/downloads");
  await page.getByRole("button", { name: "添加下载", exact: true }).click();
  let dialog = page.getByRole("dialog");
  await dialog.locator('input[type="file"]').setInputFiles({
    name: "test.torrent", mimeType: "application/x-bittorrent",
    buffer: Buffer.from("d4:infod6:lengthi1e4:name8:test.mkv12:piece lengthi16384e6:pieces20:aaaaaaaaaaaaaaaaaaaaee"),
  });
  await expect(dialog.locator(".callout")).toContainText("test.torrent");
  await expect(dialog.locator("textarea")).toHaveCount(0);
  await dialog.getByRole("button", { name: "开始下载" }).click();
  expect(await dialog.getByLabel("下载器", { exact: true }).evaluate((node: HTMLSelectElement) => node.validity.valueMissing)).toBe(true);
  await dialog.getByRole("button", { name: "取消", exact: true }).click();

  const fixture = await (await page.request.post(`/fixtures/failed-torrent/${info.project.name}`)).json();
  const before = await (await page.request.get(`/api/v1/downloads/${fixture.id}`)).json();
  await page.reload();
  const row = page.locator(".download-row").filter({ hasText: fixture.title });
  await expect(row).toContainText("未选择下载器");
  await row.getByRole("button", { name: "修改设置", exact: true }).click();
  dialog = page.getByRole("dialog", { name: "修改下载设置", exact: true });
  await expect(dialog.locator(".callout")).toContainText(fixture.title);
  await dialog.getByLabel("下载器", { exact: true }).selectOption(fixture.downloader_id);
  await page.screenshot({ path: `test-results/${info.project.name}-download-edit.png`, fullPage: true });
  await dialog.getByRole("button", { name: "保存设置", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  const saved = await (await page.request.get(`/api/v1/downloads/${fixture.id}`)).json();
  expect(saved).toMatchObject({ id: fixture.id, uri: before.uri, downloader_id: fixture.downloader_id, state: "failed" });
  await row.getByRole("button", { name: "修改设置", exact: true }).click();
  await expect(dialog.getByLabel("下载器", { exact: true })).toHaveValue(fixture.downloader_id);
  const retry = page.waitForRequest((request) => request.url().endsWith(`/downloads/${fixture.id}/action`));
  await dialog.getByRole("button", { name: "保存并重试", exact: true }).click();
  expect((await retry).postDataJSON()).toEqual({ action: "retry" });
  await expect(dialog).toHaveCount(0);
  await expect(row).toContainText("失败", { timeout: 25000 }); // Fixture downloader is deliberately offline.
  await expect(row).not.toContainText("请选择下载器");
  const tasks = await (await page.request.get("/api/v1/downloads")).json();
  expect(tasks.filter((task: any) => task.title === fixture.title)).toHaveLength(1);
});
