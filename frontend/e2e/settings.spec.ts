import { test, expect, type Page } from "@playwright/test";
import { authenticate } from "./auth";

async function settingsPage(page: Page) {
  await authenticate(page);
  await page.goto("/settings");
}

test("仓库安装、本地文件安装与规则编辑持久化", async ({ page }, info) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await settingsPage(page);
  await page.getByRole("button", { name: "来源", exact: true }).click();
  await page.getByRole("button", { name: "规则仓库", exact: true }).click();
  const catalog = page.getByRole("dialog");
  await catalog.getByRole("button", { name: "Kazumi", exact: true }).click();
  const entry = catalog
    .locator(".catalog-card")
    .filter({ hasText: "固定规则" });
  await expect(entry).toBeVisible();
  await catalog.getByLabel("搜索仓库规则").fill("没有此规则");
  await expect(
    catalog.getByText("暂无规则", { exact: true }),
  ).toBeVisible();
  await catalog.getByLabel("搜索仓库规则").fill("");
  if (
    await entry.getByRole("button", { name: "安装", exact: true }).isVisible()
  ) {
    await entry.getByRole("button", { name: "安装", exact: true }).click();
  }
  await expect(
    entry.getByRole("button", { name: "已安装", exact: true }),
  ).toBeDisabled();
  await page.screenshot({
    path: `test-results/${info.project.name}-rule-catalog.png`,
    fullPage: true,
  });
  await catalog.getByRole("button", { name: "关闭", exact: true }).click();
  await page.getByLabel("搜索已安装规则").fill("固定规则");
  await expect(
    page.locator(".rule-item").filter({ hasText: "固定规则" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "自定义安装", exact: true }).click();
  const custom = page.getByRole("dialog");
  const name = `本地规则-${info.project.name}`;
  const document = {
    name,
    version: "1.0",
    baseURL: "http://127.0.0.1:8099",
    searchURL: "/fixtures/search?q=@keyword",
    searchList: "//article",
    searchName: "//a",
    searchResult: "//a",
    chapterRoads: "//section",
    chapterResult: "//a",
  };
  await custom.getByLabel("选择 JSON 文件", { exact: true }).setInputFiles({
    name: "local-rule.json",
    mimeType: "application/json",
    buffer: Buffer.from(JSON.stringify(document)),
  });
  await expect(custom.getByLabel("规则 JSON", { exact: true })).toContainText(
    name,
  );
  await expect(
    custom.getByRole("button", { name: "校验并保存" }),
  ).toBeEnabled();
  await custom.getByRole("button", { name: "校验并保存" }).click();
  await expect(custom).not.toBeVisible();
  await page.getByLabel("搜索已安装规则").fill(name);
  const installed = page.locator(".rule-item").filter({ hasText: name });
  await installed.getByRole("button", { name: "编辑规则" }).click();
  await page
    .getByRole("dialog")
    .getByLabel("规则 JSON", { exact: true })
    .fill(JSON.stringify({ ...document, name: name + "-修改" }));
  await page.getByRole("button", { name: "校验并保存" }).click();
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await page.reload();
  await page.getByRole("button", { name: "来源", exact: true }).click();
  await page.getByLabel("搜索已安装规则").fill(name);
  await expect(
    page.locator(".rule-item").filter({ hasText: name + "-修改" }),
  ).toHaveCount(1);
  const saved = await (await page.request.get("/api/v1/rules")).json();
  expect(saved.filter((rule: any) => rule.name.startsWith(name))).toHaveLength(
    1,
  );
  expect(saved.some((rule: any) => rule.name === "固定规则")).toBe(true);
  expect(errors).toEqual([]);
});

test("删除下载器路径映射并保存后重新打开", async ({ page }, info) => {
  await settingsPage(page);
  const root = (await (await page.request.get("/api/v1/paths")).json())
    .directories[0];
  const name = `映射测试-${info.project.name}`;
  const added = await page.request.post("/api/v1/downloaders", {
    headers: { "X-Anitrick-Request": "1" },
    data: {
      name,
      kind: "aria2",
      url: "http://127.0.0.1:8099/fixtures",
      credentials: { token: "fixture-secret" },
      options: {
        save_path: "/downloads",
        archive_policy: "immediate",
        path_mappings: [
          { remote: "/downloads", local: root },
          { remote: "/other", local: root },
        ],
      },
    },
  });
  expect(added.ok()).toBe(true);
  const id = (await added.json()).id;
  await page.reload();
  await page.getByRole("button", { name: "下载器", exact: true }).click();
  const row = page.locator(".downloader-setting").filter({ hasText: name });
  await row.getByRole("button", { name: "连接与归档设置" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.locator(".path-mapping-row")).toHaveCount(2);
  await dialog.getByRole("button", { name: "添加映射", exact: true }).click();
  await dialog.getByRole("button", { name: "删除第 3 条路径映射" }).click();
  await dialog.getByRole("button", { name: "删除第 1 条路径映射" }).click();
  await expect(dialog.getByLabel("下载器看到的目录")).toHaveValue("/other");
  await page.screenshot({
    path: `test-results/${info.project.name}-mapping-delete.png`,
    fullPage: true,
  });
  await dialog.getByRole("button", { name: "保存连接" }).click();
  await expect(dialog).not.toBeVisible();
  await row.getByRole("button", { name: "连接与归档设置" }).click();
  await expect(dialog.locator(".path-mapping-row")).toHaveCount(1);
  await expect(dialog.getByLabel("下载器看到的目录")).toHaveValue("/other");
  await dialog.getByRole("button", { name: "删除第 1 条路径映射" }).click();
  await dialog.getByRole("button", { name: "保存连接" }).click();
  await expect(dialog).not.toBeVisible();
  await page.reload();
  await page.getByRole("button", { name: "下载器", exact: true }).click();
  await row.getByRole("button", { name: "连接与归档设置" }).click();
  await expect(dialog.locator(".path-mapping-row")).toHaveCount(0);
  const saved = (
    await (await page.request.get("/api/v1/downloaders")).json()
  ).find((d: any) => d.id === id);
  expect(saved.options.path_mappings).toEqual([]);
  expect(saved.options.save_path).toBe("/downloads");
  expect(saved.credentials_configured).toBe(true);
});

test("下载并发设置可保存并校验范围", async ({ page }) => {
  await settingsPage(page);
  const open = () => page.getByRole("button", { name: "命名与网络" }).click();
  await open();
  const connections = page.getByLabel("单集并发连接");
  await connections.fill("13");
  expect(await connections.evaluate((input: HTMLInputElement) => input.validity.rangeOverflow)).toBe(true);
  await connections.fill("4");
  await page.getByRole("button", { name: "保存下载与播放设置" }).click();
  await expect(page.getByText("下载与播放设置已保存")).toBeVisible();
  await page.reload();
  await open();
  await expect(connections).toHaveValue("4");
});

test("服务器检查更新保留登录管理且不直接执行升级", async ({ page }) => {
  await page.route("**/api/v1/version/latest", route => route.fulfill({json: {
    available:true, latest:"0.10.0", url:"https://github.com/azathrix/AniTrack/releases/tag/v0.10.0",
  }}));
  await settingsPage(page);
  await page.getByRole("button", {name:"系统维护"}).click();
  await page.getByRole("button", {name:"检查更新"}).click();
  await expect(page.getByText("发现新版本 v0.10.0")).toBeVisible();
  await expect(page.getByRole("link",{name:"查看发布与升级说明"})).toHaveAttribute("href",/releases\/tag\/v0\.10\.0$/);
  await expect(page.getByRole("button",{name:"下载更新"})).toHaveCount(0);
  await expect(page.locator('[aria-label="退出登录"]')).toHaveCount(1);
});
