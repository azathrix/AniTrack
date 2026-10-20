import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

for (const kind of ["downloads", "upscale"] as const) {
  test(`${kind} 季内分页与跨页全选清理`, async ({ page }) => {
    await authenticate(page);
    const endpoint = kind === "downloads" ? "downloads" : "upscale/tasks";
    let rows = Array.from({ length: 46 }, (_, i) => ({
      id: `paging-${i}`, work_id: "long-work", work_title: "长篇测试", season: i < 43 ? 1 : 2,
      episode: i + 1, title: `第 ${i + 1} 集`, name: `第 ${i + 1} 集`, height: 1080,
      state: "failed", progress: 0.4, message: "测试失败", error: "", can_cleanup: true,
      details: { builtin: true }, actions: ["retry", "cleanup"],
    }));
    await page.route(new RegExp(`/api/v1/${endpoint}(?:\\?.*)?$`), route => {
      const params = new URL(route.request().url()).searchParams;
      const pages = JSON.parse(params.get("season_pages") || "{}");
      const seasons = [1, 2].map(season => {
        const total = rows.filter(row => row.season === season).length;
        return { season, key: `long-work:${season}`, total, page_size: 20,
          page: Math.min(pages[`long-work:${season}`] || 1, Math.max(1, Math.ceil(total / 20))) };
      }).filter(season => season.total);
      const items = seasons.flatMap(season => rows.filter(row => row.season === season.season)
        .slice((season.page - 1) * 20, season.page * 20));
      return route.fulfill({ json: { items, page: 1, total_works: 1, page_size: 5,
        groups: [{ work_id: "long-work", work_title: "长篇测试", total: rows.length, seasons }] } });
    });
    await page.route(`**/api/v1/${endpoint}/selection?**`, route => {
      const season = new URL(route.request().url()).searchParams.get("season");
      return route.fulfill({ json: rows.filter(row => !season || row.season === Number(season))
        .map(({ id, work_id, season, state }) => ({ id, work_id, season, state })) });
    });
    const cleaned: string[] = [];
    if (kind === "downloads") {
      await page.route("**/api/v1/downloads/batch", route => {
        const body = route.request().postDataJSON();
        expect(body.action).toBe("cleanup");
        cleaned.push(...body.ids);
        rows = rows.filter(row => !body.ids.includes(row.id));
        return route.fulfill({ json: { results: body.ids.map((id: string) => ({ id, ok: true })) } });
      });
    } else {
      await page.route("**/api/v1/upscale/tasks/*/cleanup", route => {
        const id = route.request().url().split("/").at(-2)!;
        cleaned.push(id); rows = rows.filter(row => row.id !== id);
        return route.fulfill({ json: { ok: true } });
      });
    }
    await page.goto(`/${kind}`);
    const firstSeason = page.locator(".task-season-group").filter({ has: page.locator("summary", { hasText: "第 1 季" }) });
    const rowSelector = kind === "downloads" ? ".download-row" : ".upscale-task";
    await expect(firstSeason.locator(rowSelector)).toHaveCount(20);
    await firstSeason.getByRole("button", { name: "下一页", exact: true }).click();
    await expect(firstSeason.locator(rowSelector).first()).toContainText("第 21 集");
    await firstSeason.getByRole("checkbox", { name: "全选本季", exact: true }).check();
    await expect(page.locator(".selection-bar")).toContainText("已选 43 项");
    await firstSeason.getByRole("button", { name: "下一页", exact: true }).click();
    await expect(firstSeason.locator(rowSelector)).toHaveCount(3);
    await expect(firstSeason.getByRole("checkbox", { name: "全选本季", exact: true })).toBeChecked();
    await expect(firstSeason.getByRole("checkbox", { name: "选择 第 43 集", exact: true })).toBeChecked();
    await page.locator(".selection-bar").getByRole("button", { name: "清理", exact: true }).click();
    await expect(firstSeason).toHaveCount(0);
    expect(cleaned).toHaveLength(43);
    expect(new Set(cleaned).size).toBe(43);
    await expect(page.locator(".task-season-group")).toContainText("第 2 季");
    await expect(page.locator(rowSelector)).toHaveCount(3);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}

test("有临时文件的失败视频可以修改来源并重试", async ({ page }) => {
  await authenticate(page);
  const task = { id: "partial-video", title: "失败视频", state: "failed", progress: 0.4,
    work_id: "partial-work", work_title: "测试作品", season: 1, episode: 2, uri: "https://old.example/2.mp4",
    builtin: true, resource_type: "http", actions: ["retry", "cleanup"], can_cleanup: true,
    details: { builtin: true, local_path: "/media/partial.mp4" } };
  await page.route(/\/api\/v1\/downloads(?:\?.*)?$/, route => route.fulfill({ json: [task] }));
  let saved = false;
  await page.route("**/api/v1/downloads/partial-video", route => {
    if (route.request().method() === "PUT") {
      expect(route.request().postDataJSON().uri).toBe("https://new.example/2.mp4");
      saved = true;
    }
    return route.fulfill({ json: task });
  });
  await page.route("**/api/v1/downloads/partial-video/action", route => {
    expect(saved).toBe(true);
    expect(route.request().postDataJSON()).toEqual({ action: "retry" });
    task.state = "queued";
    return route.fulfill({ json: { id: "new-attempt" } });
  });
  await page.goto("/downloads");
  await page.locator(".download-row").getByRole("button", { name: "修改设置", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "修改下载设置" });
  await dialog.getByLabel("资源地址", { exact: true }).fill("https://new.example/2.mp4");
  await dialog.getByRole("button", { name: "保存并重试", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  expect(saved).toBe(true);
  await expect(page.locator(".download-row")).toContainText("排队中");
});
