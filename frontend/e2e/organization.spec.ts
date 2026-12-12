import { test, expect } from "@playwright/test";

test("整理状态跟随文件，已整理记录按作品季分组并可选择清除", async ({ page }, info) => {
  const file = (id: string, work: string, season: number, episode: number) => ({
    id, work_id: work, work_title: `作品 ${work}`, kind: "tv", season, episode, size: 1024,
    path: `/media/${work}/S${season}/${work}-S${season}E${String(episode).padStart(2, "0")}.mkv`,
    source: `/downloads/${work}-${episode}.mkv`, state: "organized", completed_at: "2026-10-10T00:00:00Z",
  });
  let pending = [
    { ...file("running", "A", 1, 1), attention_state: "running", organization_job: { id: "job-a", state: "running" },
      organization_activity: { phase: "复制文件", completed_bytes: 1073741824, total_bytes: 4294967296 } },
    { ...file("queued", "A", 1, 2), attention_state: "queued", organization_job: { id: "job-a", state: "running" } },
    { ...file("failed", "B", 2, 1), attention_state: "failed", attention_reason: "目标目录不可写", organization_job: { id: "job-b", state: "failed" } },
  ];
  let records = [
    ...Array.from({ length: 25 }, (_, i) => file(`a-${i + 1}`, "A", 1, i + 1)),
    file("a-season2", "A", 2, 1),
    ...["B", "C", "D", "E", "F"].map(work => file(work, work, 1, 1)),
  ];
  let retry = "";
  let cleared: string[] = [];
  let rejectCleanup = false;
  await page.route("**/api/v1/**", route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/auth/status")) return route.fulfill({ json: { initialized: true, authenticated: true } });
    if (path.endsWith("/libraries")) return route.fulfill({ json: [] });
    if (path.endsWith("/files")) return route.fulfill({ json: pending });
    if (path.endsWith("/organization/history")) return route.fulfill({ json: records });
    if (path.endsWith("/organization/history/cleanup")) {
      if (rejectCleanup) { rejectCleanup = false; return route.fulfill({ status: 503, json: { detail: "清除失败，请重试" } }); }
      cleared = route.request().postDataJSON().ids;
      records = records.filter(row => !cleared.includes(row.id));
      return route.fulfill({ json: { cleared: cleared.length } });
    }
    if (path.endsWith("/retry")) {
      retry = path;
      pending = pending.map(row => row.id === "failed" ? { ...row, attention_state: "queued", organization_job: { id: "job-b", state: "queued" } } : row);
      return route.fulfill({ json: { id: "job-b" } });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto("/organize");
  await expect(page.locator(".organization-feedback")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "整理记录", exact: true })).toHaveCount(0);
  const running = page.getByRole("row").filter({ hasText: "A-S1E01.mkv" });
  await expect(running.getByText("整理中", { exact: true })).toBeVisible();
  await expect(running.locator(".organization-activity")).toContainText("复制文件");
  await expect(running.locator(".organization-activity")).toContainText("25%");
  await expect(running.getByRole("checkbox")).toBeDisabled();
  const queued = page.getByRole("row").filter({ hasText: "A-S1E02.mkv" });
  await expect(queued.getByText("排队中", { exact: true })).toBeVisible();
  await expect(queued.locator(".organization-activity")).toHaveCount(0);
  const failed = page.getByRole("row").filter({ hasText: "B-S2E01.mkv" });
  await expect(failed.getByText("目标目录不可写", { exact: true })).toBeVisible();
  await page.screenshot({ path: `test-results/${info.project.name}-organization-status.png`, fullPage: true });
  await failed.getByRole("button", { name: "重试", exact: true }).click();
  await expect.poll(() => retry).toBe("/api/v1/jobs/job-b/retry");
  await expect(failed.getByText("排队中", { exact: true })).toBeVisible();
  pending = pending.filter(row => row.id !== "running");
  await expect(running).toHaveCount(0, { timeout: 10000 });
  await page.getByRole("button", { name: "已整理", exact: true }).click();
  await expect(page.getByRole("region", { name: "作品 作品 A", exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "作品 作品 F", exact: true })).toHaveCount(0);
  await page.screenshot({ path: `test-results/${info.project.name}-organization-history.png`, fullPage: true });
  await page.getByRole("checkbox", { name: "全选作品 作品 A", exact: true }).check();
  await expect(page.getByRole("checkbox", { name: "已选择 26 条记录", exact: true })).toHaveJSProperty("indeterminate", true);
  await page.getByRole("checkbox", { name: "全选作品 作品 A", exact: true }).uncheck();
  await page.getByRole("button", { name: "展开 作品 A · 第 1 季", exact: true }).click();
  const season = page.getByRole("region", { name: "作品 A · 第 1 季", exact: true });
  await season.getByRole("row").filter({ hasText: "A-S1E01.mkv" }).getByRole("button", { name: "清除", exact: true }).click();
  await expect.poll(() => cleared).toEqual(["a-1"]);
  await season.getByRole("checkbox", { name: "选择记录 A-S1E02.mkv", exact: true }).check();
  await season.getByRole("button", { name: "下一页", exact: true }).click();
  await season.getByRole("checkbox", { name: "选择记录 A-S1E22.mkv", exact: true }).check();
  await page.getByRole("button", { name: "清除所选", exact: true }).click();
  await expect.poll(() => [...cleared].sort()).toEqual(["a-2", "a-22"]);
  await page.getByRole("navigation", { name: "作品分页" }).getByRole("button", { name: "下一页", exact: true }).click();
  await expect(page.getByRole("region", { name: "作品 作品 F", exact: true })).toBeVisible();
  await page.getByRole("checkbox", { name: "全选作品 作品 F", exact: true }).check();
  await page.getByRole("button", { name: "清除所选", exact: true }).click();
  await expect.poll(() => cleared).toEqual(["F"]);
  const remaining = records.length;
  rejectCleanup = true;
  await page.getByRole("button", { name: "清除全部", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("清除失败，请重试");
  expect(records).toHaveLength(remaining);
  await page.getByRole("button", { name: "清除全部", exact: true }).click();
  await expect(page.getByText("暂无整理记录", { exact: true })).toBeVisible();
  expect(cleared).toHaveLength(remaining);
  await page.reload();
  await page.getByRole("button", { name: "已整理", exact: true }).click();
  await expect(page.getByText("暂无整理记录", { exact: true })).toBeVisible();
});
