import { test, expect } from "@playwright/test";
import { authenticate } from "./auth";

test("发现滚动加载、分类与搜索分页及移动端宽度", async ({ page }) => {
  await authenticate(page);
  const requests: string[] = [];
  await page.route("**/api/v1/discover?*", route => {
    const url = new URL(route.request().url());
    const offset = Number(url.searchParams.get("offset"));
    const tag = url.searchParams.get("q") || url.searchParams.get("tag") || "热门";
    requests.push(`${tag}:${offset}`);
    return route.fulfill({ json: Array.from({ length: offset === 0 ? 20 : offset === 20 ? 1 : 0 }, (_, n) => ({ external_id: `${tag}-${offset + n}`, title: `${tag} ${offset + n}`, kind: "tv" })) });
  });
  await page.goto("/discover");
  await expect(page.locator(".work-card")).toHaveCount(20);
  await expect(page.getByRole("button", { name: "加载更多" })).toHaveCount(0);
  await page.locator(".discovery-load-more").scrollIntoViewIfNeeded();
  await expect(page.locator(".work-card")).toHaveCount(21);
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  await expect(page.locator(".discovery-load-more")).toHaveCount(0);
  expect(requests).toEqual(["热门:0", "热门:20", "热门:21"]);
  await expect(page.locator(".discovery-categories summary")).toHaveCount(0);
  await page.getByRole("button", { name: "恋爱", exact: true }).click();
  await expect(page.locator(".work-card")).toHaveCount(20);
  await expect(page.locator(".work-card").first()).toContainText("恋爱 0");
  await page.locator(".discovery-load-more").scrollIntoViewIfNeeded();
  await expect(page.locator(".work-card")).toHaveCount(21);
  await expect(page.locator(".work-card").last()).toContainText("恋爱 20");
  await page.getByPlaceholder("发现一部番剧…").fill("星河");
  await page.locator(".inline-search").getByRole("button", { name: "搜索", exact: true }).click();
  await expect(page.locator(".work-card")).toHaveCount(20);
  await expect(page.locator(".work-card").first()).toContainText("星河 0");
  await page.locator(".discovery-load-more").scrollIntoViewIfNeeded();
  await expect(page.locator(".work-card")).toHaveCount(21);
  await expect(page.locator(".work-card").last()).toContainText("星河 20");
  await expect(page).toHaveURL(/\/discover\/search\?/);
  const searchRequests = requests.filter(r => r.startsWith("星河")).length;
  await page.getByRole("button", { name: "返回", exact: true }).click();
  await expect(page.locator(".work-card").last()).toContainText("恋爱 20");
  await page.goForward();
  await expect(page.locator(".work-card").last()).toContainText("星河 20");
  expect(requests.filter(r => r.startsWith("星河"))).toHaveLength(searchRequests);
  await page.getByRole("button", { name: "返回", exact: true }).click();
  await page.getByRole("button", { name: "放送时间表", exact: true }).click();
  await expect(page.locator(".work-card")).toHaveCount(20);
  await expect(page.locator(".discovery-load-more")).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
});

test("发现追加失败保留列表并可重试，重复页停止加载", async ({ page }) => {
  await authenticate(page);
  let fail = true;
  const requests: number[] = [];
  const items = Array.from({ length: 20 }, (_, n) => ({ external_id: `retry-${n}`, title: `作品 ${n}`, kind: "tv" }));
  await page.route("**/api/v1/discover?*", route => {
    const offset = Number(new URL(route.request().url()).searchParams.get("offset"));
    requests.push(offset);
    if (offset && fail) return route.fulfill({ status: 503, json: { detail: "测试连接失败" } });
    return route.fulfill({ json: offset === 20 ? [...items, { external_id: "retry-20", title: "作品 20", kind: "tv" }] : items });
  });
  await page.goto("/discover");
  await expect(page.locator(".work-card")).toHaveCount(20);
  await page.locator(".discovery-load-more").scrollIntoViewIfNeeded();
  await expect(page.locator(".discovery-load-more").getByRole("button", { name: "重试" })).toBeVisible();
  await expect(page.locator(".work-card")).toHaveCount(20);
  expect(requests).toEqual([0, 20, 20]);
  fail = false;
  await page.getByRole("button", { name: "重试", exact: true }).click();
  await expect(page.locator(".work-card")).toHaveCount(21);
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  await expect(page.locator(".discovery-load-more")).toHaveCount(0);
  expect(requests).toEqual([0, 20, 20, 20, 41]);
});

test("聚合 RSS 入口与下载跨页批量重试", async ({ page }) => {
  await authenticate(page);
  await page.goto("/subscriptions");
  await expect(page.locator(".info-banner")).toHaveCount(0);
  await page.getByRole("button", { name: "RSS", exact: true }).click();
  await page.getByRole("button", { name: "添加 RSS", exact: true }).click();
  const form = page.getByRole("dialog", { name: "RSS", exact: true });
  await expect(form.getByLabel("RSS 地址", { exact: true })).toBeVisible();
  await expect(form.getByLabel("作品", { exact: true })).toHaveCount(0);
  await form.getByRole("button", { name: "关闭", exact: true }).click();
  const rows = Array.from({ length: 25 }, (_, n) => ({ id: `task-${n}`, title: `测试下载 ${n}`, state: "failed", progress: 0, actions: ["retry", "cleanup"], details: { builtin: true } }));
  let submitted: string[] = [];
  await page.route(/\/api\/v1\/downloads(?:\?.*)?$/, route => route.fulfill({ json: rows }));
  await page.route("**/api/v1/downloads/batch", route => { submitted = route.request().postDataJSON().ids; return route.fulfill({ json: { results: submitted.map(id => ({ id, ok: true })) } }); });
  await page.goto("/downloads");
  await page.getByRole("checkbox", { name: "选择 测试下载 0", exact: true }).check();
  await page.getByRole("button", { name: "下一页", exact: true }).click();
  await expect(page.locator(".download-row")).toHaveCount(5);
  await page.getByRole("checkbox", { name: "选择 测试下载 24", exact: true }).check();
  await page.locator(".selection-bar").getByRole("button", { name: "重试", exact: true }).click();
  await expect.poll(() => submitted.length).toBe(2);
  expect(submitted).toEqual(["task-0", "task-24"]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
});

test("任务按作品和季分页，顶部精简与当前星期", async ({ page }, info) => {
  await authenticate(page);
  const rows = Array.from({ length: 7 }, (_, w) => Array.from({ length: w === 0 ? 26 : 1 }, (_, e) => ({
    id: `${w}-${e}`, work_id: `work-${w}`, work_title: `作品 ${w}`, season: e === 25 ? 2 : 1,
    name: `第 ${e + 1} 集`, title: `第 ${e + 1} 集`, state: "failed", progress: 0, height: 1080, details: {},
  }))).flat();
  const paginated = (request: string) => {
    const page = Number(new URL(request).searchParams.get("page") || 1);
    return { items: rows.filter(row => Number(row.work_id.slice(5)) >= (page - 1) * 5 && Number(row.work_id.slice(5)) < page * 5), page, total_works: 7, page_size: 5 };
  };
  await page.route(/\/api\/v1\/upscale\/tasks(?:\?.*)?$/, route => route.fulfill({ json: paginated(route.request().url()) }));
  await page.route(/\/api\/v1\/downloads(?:\?.*)?$/, route => route.fulfill({ json: paginated(route.request().url()) }));
  for (const path of ["/upscale", "/downloads"]) {
    await page.goto(path);
    await expect(page.locator(".task-work-group")).toHaveCount(5);
    const first = page.locator(".task-work-group").first();
    await expect(first.locator(".task-season-group")).toHaveCount(2);
    await first.getByRole("checkbox", { name: "全选作品", exact: true }).check();
    await expect(page.locator(".selection-bar")).toContainText("已选 26 项");
    await first.getByRole("button", { name: "下一页", exact: true }).click();
    await expect(first.locator(".task-season-group").first().locator(".upscale-task, .download-row")).toHaveCount(5);
    await page.locator(".task-groups > nav").getByRole("button", { name: "下一页", exact: true }).click();
    await expect(page.locator(".task-work-group")).toHaveCount(2);
    await page.locator(".selection-bar").getByRole("checkbox").check();
    await expect(page.locator(".selection-bar")).toContainText("已选 28 项");
    await page.locator(".selection-bar").getByRole("checkbox").uncheck();
    await expect(page.locator(".selection-bar")).toContainText("已选 26 项");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  }
  await page.route("**/api/v1/discover?*", route => route.fulfill({ json: [] }));
  await page.goto("/discover");
  await expect(page.locator(".global-search, .topbar-actions")).toHaveCount(0);
  await page.getByRole("button", { name: "放送时间表" }).click();
  const day = await page.evaluate(() => new Date().getDay() || 7);
  await expect(page.locator(".weekday-tabs .active")).toHaveText(["", "周一", "周二", "周三", "周四", "周五", "周六", "周日"][day]);
  await page.screenshot({ path: `test-results/${info.project.name}-simplified.png` });
});
