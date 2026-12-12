import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

test("按路径识别跨季文件，取消不保存，确认后预览无同名冲突", async ({ page }, info) => {
  await authenticate(page);
  const headers = { "X-Anitrick-Request": "1" };
  const externalId = info.project.name === "desktop" ? "880191" : "880192";
  await page.route("**/api/v1/metadata/search?*", route => route.fulfill({ json: [
    { provider: "tmdb", external_id: externalId, title: "星河日记", year: 2026, kind: "tv" },
  ] }));
  const fixture = await (await page.request.post(`/fixtures/season-mapping/${info.project.name}`)).json();
  const files = (await (await page.request.get("/api/v1/files")).json()).filter((f: any) => f.work_id === fixture.work_id);
  expect(files).toHaveLength(12);
  const initial = await page.request.post("/api/v1/organization/preview", { headers, data: { file_ids: files.map((f: any) => f.id) } });
  expect(initial.status()).toBe(200);
  await page.goto("/organize");
  await page.getByRole("checkbox", { name: `全选作品 ${fixture.title}`, exact: true }).check();
  await page.locator(".selection-bar").getByRole("button", { name: "匹配", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "匹配", exact: true });
  await dialog.getByRole("button", { name: "按路径识别", exact: true }).click();
  const directory = dialog.locator(".mapping-file").filter({ hasText: "第二季 (2019)" }).first();
  await expect(directory.getByRole("spinbutton", { name: "季", exact: true })).toHaveValue("2");
  await expect(dialog.locator(".mapping-file")).toHaveCount(10);
  await dialog.getByRole("button", { name: "下一页", exact: true }).click();
  await expect(dialog.locator(".mapping-file")).toHaveCount(2);
  for (const row of await dialog.locator(".mapping-file").all()) {
    const path = await row.locator(".mapping-directory").innerText();
    const season = path.includes("第一季") ? "1" : path.includes("第二季") ? "2" : "3";
    await expect(row.getByRole("spinbutton", { name: "季", exact: true })).toHaveValue(season);
  }
  await dialog.getByRole("button", { name: "取消", exact: true }).click();
  let saved = (await (await page.request.get("/api/v1/files")).json()).filter((f: any) => files.some((original: any) => original.id === f.id));
  expect(saved.every((f: any) => f.season === 1)).toBe(true);

  await page.locator(".selection-bar").getByRole("button", { name: "匹配", exact: true }).click();
  await dialog.getByRole("button", { name: "按路径识别", exact: true }).click();
  await expect(dialog.locator(".mapping-file").filter({ hasText: "第三季 (2020)" }).first().getByRole("spinbutton", { name: "季", exact: true })).toHaveValue("3");
  await dialog.getByLabel("元数据来源", { exact: true }).selectOption("tmdb");
  await dialog.getByLabel("作品名称", { exact: true }).fill("星河日记");
  await dialog.getByRole("button", { name: "查找", exact: true }).click();
  await dialog.locator(".candidate").filter({ hasText: "2026" }).click();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await page.screenshot({ path: `test-results/${info.project.name}-season-mapping.png` });
  await dialog.getByRole("button", { name: "确认匹配", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  saved = (await (await page.request.get("/api/v1/files")).json()).filter((f: any) => files.some((original: any) => original.id === f.id));
  expect(saved.map((f: any) => f.season).sort()).toEqual([1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3]);
  const response = await page.request.post("/api/v1/organization/preview", { headers, data: { file_ids: files.map((f: any) => f.id) } });
  expect(response.status()).toBe(200);
  const plan = await response.json();
  expect(plan.entries.every((e: any) => e.status === "ready")).toBe(true);
  expect(new Set(plan.entries.map((e: any) => e.target)).size).toBe(12);
});
