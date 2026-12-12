import { test, expect, type Page } from "@playwright/test";
import { authenticate } from "./auth";

async function organizationWork(page: Page, title: string) {
  const record = page.getByRole("region", { name: `作品 ${title}`, exact: true });
  const pagination = page.getByRole("navigation", { name: "作品分页", exact: true });
  for (let attempt = 0; attempt < 20; attempt++) {
    await expect(page.locator(".loading")).toHaveCount(0);
    if (await record.count()) break;
    const next = pagination.getByRole("button", { name: "下一页", exact: true });
    if (!await next.count() || !await next.isEnabled()) break;
    const previous = await pagination.textContent();
    await next.click();
    await expect.poll(() => pagination.textContent()).not.toBe(previous);
  }
  return record;
}

async function previewFromDetail(page: Page, title: string) {
  await page.goto(`/?q=${encodeURIComponent(title)}`);
  await page.getByRole("heading", { name: title, exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "更多", exact: true }).click();
  await page.getByRole("menuitem", { name: "整理", exact: true }).click();
  const chooser = page.getByRole("dialog", { name: "整理", exact: true });
  await chooser.getByRole("checkbox", { name: `全选作品 ${title}`, exact: true }).check();
  await chooser.getByRole("button", { name: "预览", exact: true }).click();
}

async function returnToOrganize(page: Page, title: string) {
  await page.getByRole("dialog", { name: "确认整理", exact: true })
    .getByRole("button", { name: "返回修改" }).click();
  await page.getByRole("dialog", { name: "整理", exact: true })
    .getByRole("button", { name: "关闭", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "关闭", exact: true }).click();
  await page.goto("/organize");
  await organizationWork(page, title);
}

test("首次设置、媒体扫描、海报库与整理预览", async ({ page }, info) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await authenticate(page);
  const result = await page.request.get("/api/v1/paths");
  const root = (await result.json()).directories[0];
  await page.goto("/settings");
  const libs = await (await page.request.get("/api/v1/libraries")).json();
  if (!libs.some((library: any) => library.name === "测试番剧库")) {
    await page.getByRole("button", { name: "添加目录" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("媒体库名称").fill("测试番剧库");
    await dialog.getByPlaceholder("容器内的挂载目录").fill(root + "/shows");
    await dialog.getByRole("button", { name: "检查目录权限" }).click();
    await expect(page.getByRole("status")).toContainText("目录读写检查通过");
    await dialog.getByRole("button", { name: "保存媒体库" }).click();
    await expect(dialog).not.toBeVisible();
  }
  await page
    .locator(".settings-item")
    .filter({ hasText: "测试番剧库" })
    .getByRole("button", { name: "扫描", exact: true })
    .click();
  await page.goto(`/?q=${encodeURIComponent("星河日记")}`);
  await expect(
    page.getByRole("heading", { name: "星河日记", exact: true }),
  ).toBeVisible({ timeout: 25000 });
  await page.screenshot({
    path: `test-results/${info.project.name}-library.png`,
    fullPage: true,
  });
  await page.getByRole("heading", { name: "星河日记", exact: true }).click();
  const detail = page.getByRole("dialog");
  await detail.getByRole("button", { name: "元数据", exact: true }).click();
  await expect(detail.getByText("TMDB 作品 9990001", { exact: true })).toBeVisible();
  await detail.getByRole("button", { name: /^文件/ }).click();
  await expect(detail.getByText(/星河日记.*S01E01.*mkv/)).toBeVisible();
  await detail.getByRole("button", { name: "更多", exact: true }).click();
  await detail.getByRole("menuitem", { name: "匹配", exact: true }).click();
  const matching = page.getByRole("dialog", { name: "匹配", exact: true });
  await matching.getByRole("button", { name: "查找", exact: true }).click();
  await matching.locator(".candidate").filter({ hasText: "9990001" }).click();
  await expect(matching.locator(".selected-work img")).toBeVisible();
  await page.screenshot({
    path: `test-results/${info.project.name}-matching.png`,
    fullPage: true,
  });
  await matching.getByRole("button", { name: "确认匹配", exact: true }).click();
  await expect(matching).not.toBeVisible();
  await detail.getByRole("button", { name: "关闭", exact: true }).click();
  await page.goto("/organize");
  await expect(
    page.getByRole("region", { name: "作品 星河日记", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "已归档", exact: true }),
  ).toHaveCount(0);
  await page.goto("/");
  await previewFromDetail(page, "星河日记");
  await expect(
    page.getByRole("dialog").getByText("tvshow.nfo", { exact: false }),
  ).toBeVisible();
  await page.screenshot({
    path: `test-results/${info.project.name}-organize.png`,
    fullPage: true,
  });
  await returnToOrganize(page, "星河日记");
  await page
    .getByRole("checkbox", { name: "全选作品 星河日记", exact: true })
    .check();
  await page.getByRole("button", { name: "预览整理" }).click();
  const preview = page.getByRole("dialog");
  await preview.getByRole("button", { name: "调整本次命名" }).click();
  await preview
    .getByLabel("剧集文件模板", { exact: true })
    .fill("{title} - S{season:02d}E{episode:02d} 测试");
  await expect(preview.locator(".path-change code").last()).toContainText(
    "测试.mkv",
  );
  await preview.getByRole("button", { name: "确认", exact: true }).click();
  await expect(preview).not.toBeVisible();
  await expect
    .poll(
      async () => {
        const items = await (await page.request.get("/api/v1/files")).json();
        return items.some(
          (item: any) =>
            item.state === "organized" && item.path.endsWith("测试.mkv"),
        );
      },
      { timeout: 25000 },
    )
    .toBe(true);
  await expect(page.getByLabel("最近整理任务")).toHaveCount(0, {
    timeout: 10000,
  });
  await page.getByRole("button", { name: "待处理", exact: true }).click();
  await expect(
    page.getByRole("checkbox", { name: "全选作品 星河日记", exact: true }),
  ).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("电影整理完成后移出待处理，季集无需确认", async ({ page }, info) => {
  await authenticate(page);
  const headers = { "X-Anitrick-Request": "1" };
  const root = (await (await page.request.get("/api/v1/paths")).json())
    .directories[0];
  const title = `月光列车-${info.project.name}`;
  const created = await page.request.post("/api/v1/libraries", {
    headers,
    data: {
      name: `电影回归-${info.project.name}`,
      kind: "movie",
      path: root + `/movies-${info.project.name}`,
    },
  });
  expect(created.ok()).toBe(true);
  const library = await created.json();
  await page.request.post(`/api/v1/libraries/${library.id}/scan`, { headers });
  await expect
    .poll(
      async () =>
        (await (await page.request.get("/api/v1/files")).json()).some(
          (file: any) => file.work_title === title,
        ),
      { timeout: 25000 },
    )
    .toBe(true);
  await page.goto("/organize");
  await expect(
    page.getByRole("button", { name: "待处理", exact: true }),
  ).toHaveClass("active");
  const fileRow = page.locator("tbody tr").filter({
    has: page.getByRole("checkbox", {
      name: `选择文件 ${title}.mkv`,
      exact: true,
    }),
  });
  await expect(fileRow).toHaveCount(0);
  await page.goto("/");
  await previewFromDetail(page, title);
  await returnToOrganize(page, title);
  await expect(fileRow).toBeVisible();
  await expect(fileRow.getByRole("cell", { name: "电影", exact: true })).toBeVisible();
  await fileRow.getByRole("checkbox").check();
  await page.getByRole("button", { name: "预览整理", exact: true }).click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "确认", exact: true })
    .click();
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await expect(page.getByLabel("最近整理任务")).toHaveCount(0, {
    timeout: 25000,
  });
  await expect(fileRow).toHaveCount(0);
  await page.screenshot({
    path: `test-results/${info.project.name}-movie-organized.png`,
    fullPage: true,
  });
  await page.goto(`/?q=${encodeURIComponent(title)}`);
  await page.getByRole("heading", { name: title, exact: true }).click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: /^文件/ })
    .click();
  await expect(
    page.getByRole("dialog").getByText("已归档", { exact: true }),
  ).toBeVisible();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "关闭", exact: true })
    .click();
  await page.goto("/organize");
  await page.reload();
  await expect(
    page.getByRole("button", { name: "待处理", exact: true }),
  ).toHaveClass("active");
  await expect(fileRow).toHaveCount(0);
  await page.getByRole("button", { name: "已整理", exact: true }).click();
  const record = await organizationWork(page, title);
  await expect(record.getByText("已整理", { exact: true })).toBeVisible();
  await expect(record.getByRole("button", { name: "清除", exact: true })).toBeVisible();
  await expect(
    record.getByRole("button", { name: "确认", exact: true }),
  ).toHaveCount(0);
});

test("导航、深浅主题、下载表单与移动端宽度", async ({ page }, info) => {
  await authenticate(page);
  await page.goto("/downloads");
  await expect(
    page.getByRole("heading", { name: "下载", exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "添加下载", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByLabel("资源地址")).toBeVisible();
  await dialog.getByLabel("归档媒体库").selectOption({ index: 1 });
  await expect(dialog.getByText("完成后待整理", { exact: true })).toBeVisible();
  await dialog.getByLabel("资源类型").selectOption("page");
  await dialog
    .getByLabel("资源地址")
    .fill("https://example.com/watch/episode-1");
  await expect(dialog.getByLabel("资源地址")).toHaveValue(
    "https://example.com/watch/episode-1",
  );
  await dialog.getByRole("button", { name: "取消", exact: true }).click();
  await expect(page.getByRole("button", { name: "切换深色" })).toHaveCount(0);
  await page.screenshot({
    path: `test-results/${info.project.name}-downloads-dark.png`,
    fullPage: true,
  });
  await page.goto("/subscriptions");
  await expect(
    page.getByRole("heading", { name: "追番", exact: true }),
  ).toBeVisible();
  await page.goto("/settings");
  await page.getByRole("button", { name: "下载器", exact: true }).click();
  await page.getByRole("button", { name: "接入下载器", exact: true }).click();
  await page
    .getByRole("dialog")
    .getByLabel("类型", { exact: true })
    .selectOption("aria2");
  await expect(page.getByRole("dialog").getByLabel("RPC 密钥")).toBeVisible();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "关闭", exact: true })
    .click();
  const dimensions = await page.evaluate(() => ({
    width: innerWidth,
    body: document.documentElement.scrollWidth,
  }));
  expect(dimensions.body).toBeLessThanOrEqual(dimensions.width + 1);
});
test("补全搜索、订阅预览与断连后的重试", async ({ page }, info) => {
  await authenticate(page);
  const headers = { "X-Anitrick-Request": "1" };
  const ds = await (await page.request.get("/api/v1/downloaders")).json();
  const downloader =
    ds[0] ||
    (await (
      await page.request.post("/api/v1/downloaders", {
        headers,
        data: {
          name: "测试 aria2",
          kind: "aria2",
          url: "http://127.0.0.1:8099/fixtures",
        },
      })
    ).json());
  const feeds = await (await page.request.get("/api/v1/feeds")).json();
  if (!feeds.length)
    await page.request.post("/api/v1/feeds", {
      headers,
      data: { name: "固定 RSS", url: "http://127.0.0.1:8099/fixtures/rss" },
    });
  await expect
    .poll(
      async () =>
        (await (await page.request.get("/api/v1/resources")).json()).length,
      { timeout: 20000 },
    )
    .toBeGreaterThan(0);
  const works = await (await page.request.get("/api/v1/works")).json();
  const work = works.find((w: any) => w.title === "星河日记");
  const legacy = await page.request.post("/api/v1/subscriptions", { headers, data: { work_id: work.id, library_id: work.library_id, downloader_id: downloader.id, enabled: false } });
  expect(legacy.ok()).toBeTruthy();
  await page.goto("/subscriptions");
  await page.getByRole("button", { name: "RSS", exact: true }).click();
  await page.locator(".subscription-card").filter({ hasText: "星河日记" }).first().getByRole("button", { name: "预览", exact: true }).click();
  await expect(
    page.getByRole("dialog").getByText(/符合条件，可以下载|已有下载记录/),
  ).toBeVisible();
  await page.screenshot({
    path: `test-results/${info.project.name}-subscription.png`,
    fullPage: true,
  });
  await page.goto(`/?q=${encodeURIComponent("星河日记")}`);
  await page.getByRole("heading", { name: "星河日记", exact: true }).click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "补全资源" })
    .click();
  const search = page.getByRole("dialog").last();
  await search.getByRole("button", { name: "搜索", exact: true }).click();
  await search.locator(".source-card").filter({ hasText: "星河日记 - 02 [1080p]" }).first().click();
  await page.getByRole("dialog").last().getByRole("button", { name: "下载此资源", exact: true }).click();
  const download = page.getByRole("dialog").last();
  await download
    .getByLabel("下载器", { exact: true })
    .selectOption(downloader.id);
  await expect(download.getByText("完成后自动归档", { exact: true })).toBeVisible();
  const submittedDownload = page.waitForResponse((response) =>
    response.url().endsWith("/api/v1/downloads") && response.request().method() === "POST");
  await download.getByRole("button", { name: "开始下载" }).click();
  const response = await submittedDownload;
  expect(response.request().postDataJSON()).toMatchObject({ origin: "resource", season: 1, episode: 2 });
  expect(response.ok()).toBeTruthy();
  const task = await response.json();
  const detail = page.getByRole("dialog", { name: "作品详情", exact: true });
  await expect(detail).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(1);
  await detail.getByRole("button", { name: "关闭", exact: true }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.goto("/downloads");
  const row = page.locator(".download-row").filter({ hasText: "星河日记 - 02 [1080p]" });
  await expect(page.locator(".task-work-group").first()).toBeVisible();
  // 重用已有任务时创建时间不变，作品可能已经排到后面的分页。
  const pages = page.locator(".task-groups > nav");
  const next = pages.getByRole("button", { name: "下一页", exact: true });
  while (!(await row.count()) && await next.count() && await next.isEnabled()) {
    const previous = await pages.textContent();
    await next.click();
    await expect(pages).not.toHaveText(previous!);
  }
  const failed = row.getByText("失败", { exact: true });
  await expect(failed).toBeVisible({ timeout: 25000 });
  const retry = page.waitForResponse((result) =>
    result.url().endsWith(`/api/v1/downloads/${task.id}/action`) && result.request().method() === "POST");
  await row.getByRole("button", { name: "重试", exact: true }).click();
  const retried = await retry;
  expect(retried.request().postDataJSON()).toMatchObject({ action: "retry" });
  expect(retried.ok()).toBeTruthy();
  await expect(failed).toBeVisible({ timeout: 25000 });
});
