import { test, expect } from "@playwright/test";

test("媒体库按自建库切换，筛选和批量操作不串库", async ({ page }, info) => {
  const libraries = [
    { id: "anime", name: "动画收藏", kind: "tv" },
    { id: "series", name: "电视剧收藏", kind: "tv" },
    ...Array.from({ length: 8 }, (_, i) => ({ id: `empty-${i}`, name: `自建媒体库 ${i + 1}`, kind: "tv" })),
  ];
  const works = [
    { id: "one", title: "动画作品", library_id: "anime", kind: "tv", confirmed: true, total: 0, file_count: 1 },
    { id: "two", title: "电视剧作品", library_id: "series", kind: "tv", confirmed: false, total: 0, file_count: 1 },
  ];
  let scanned = "";
  let previewed: string[] = [];
  let previewLibrary = "";
  await page.route("**/api/v1/**", route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/auth/status")) return route.fulfill({ json: { initialized: true, authenticated: true } });
    if (url.pathname.endsWith("/libraries")) return route.fulfill({ json: libraries });
    if (url.pathname.endsWith("/scan")) {
      scanned = url.pathname.split("/").at(-2)!;
      return route.fulfill({ json: { id: "scan-task" } });
    }
    if (url.pathname.endsWith("/works")) {
      const library = url.searchParams.get("library_id"), status = url.searchParams.get("status");
      return route.fulfill({ json: works.filter(work => (!library || work.library_id === library)
        && (status !== "unmatched" || !work.confirmed)) });
    }
    if (url.pathname.endsWith("/files")) return route.fulfill({ json: [
      { id: "local-file", work_id: "one", library_id: "anime", state: "matched" },
      { id: "other-library-file", work_id: "one", library_id: "series", state: "matched" },
    ] });
    if (url.pathname.endsWith("/organization/preview")) {
      previewed = route.request().postDataJSON().file_ids;
      previewLibrary = route.request().postDataJSON().library_id;
      return route.fulfill({ status: 400, json: { detail: "测试仅检查预览范围" } });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto("/");
  const tabs = page.getByRole("tablist", { name: "媒体库", exact: true });
  await expect(tabs.getByRole("tab")).toHaveCount(11);
  await expect(page.locator(".work-card")).toHaveCount(2);
  await tabs.getByRole("tab", { name: "动画收藏" }).click();
  await expect(page.locator(".work-card")).toHaveCount(1);
  await expect(page.getByRole("heading", { name: "动画作品", exact: true })).toBeVisible();
  await page.locator(".card-select input").check();
  await page.getByRole("button", { name: "预览整理", exact: true }).click();
  await expect.poll(() => previewed).toEqual(["local-file"]);
  expect(previewLibrary).toBe("anime");
  await page.getByRole("button", { name: "扫描媒体", exact: true }).click();
  await expect.poll(() => scanned).toBe("anime");
  await tabs.getByRole("tab", { name: "电视剧收藏" }).click();
  await expect(page.locator(".selection-bar")).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "电视剧作品", exact: true })).toBeVisible();
  await page.getByRole("combobox", { name: "媒体状态" }).selectOption("unmatched");
  await expect(page.locator(".work-card")).toHaveCount(1);
  await page.getByRole("button", { name: "列表视图" }).click();
  await expect(page.locator(".work-list .work-card")).toHaveCount(1);
  await page.reload();
  await expect(tabs.getByRole("tab", { name: "电视剧收藏" })).toHaveAttribute("aria-selected", "true");
  await tabs.getByRole("tab", { name: "自建媒体库 8", exact: true }).click();
  await expect(page.getByText("没有符合条件的作品", { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
  await tabs.getByRole("tab", { name: /全部作品/ }).click();
  await expect(page.locator(".work-card")).toHaveCount(2);
  await page.screenshot({ path: `test-results/${info.project.name}-library-tabs.png`, fullPage: true });
});
