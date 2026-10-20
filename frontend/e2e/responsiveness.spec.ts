import { test, expect, type Page, type Route } from "@playwright/test";

async function mockCommon(page: Page) {
  await page.route("**/api/v1/**", route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/auth/status")) return route.fulfill({ json: { initialized: true, authenticated: true } });
    if (path.endsWith("/summary")) return route.fulfill({ json: {} });
    if (path.endsWith("/playback/history")) return route.fulfill({ json: { items: [], total: 0, page: 1, page_size: 5 } });
    return route.fulfill({ json: [] });
  });
}

const importWork = { id: "imported", title: "录入测试", kind: "tv", confirmed: true, external_ids: { tmdb: "501" },
  library_id: "library", files: [], mappings: [], subscriptions: [], seasons: [], episodes: [], file_count: 0,
  total: 0, collected: 0, missing: 0, website_bindings: {}, metadata_source: { provider: "tmdb", season: 1 } };

test("录入搜索不刷新业务列表，慢录入有状态且失败后可重试", async ({ page }) => {
  await mockCommon(page);
  let reads = 0, saved = false, attempts = 0;
  let pendingSearch: Route | undefined, pendingCollect: Route | undefined;
  await page.route("**/api/v1/summary", route => { reads++; return route.fulfill({ json: {} }); });
  await page.route("**/api/v1/works", route => { reads++; return route.fulfill({ json: saved ? [importWork] : [] }); });
  await page.route("**/api/v1/works/imported?*", route => route.fulfill({ json: importWork }));
  await page.route("**/api/v1/libraries", route => route.fulfill({ json: [{ id: "library", name: "剧集库", kind: "tv" }] }));
  await page.route("**/api/v1/resources/binding?*", route => route.fulfill({ json: null }));
  await page.route("**/api/v1/discover/cinema?*", route => route.fulfill({ json: {
    items: [{ title: "录入测试", kind: "tv", rule_id: "source", source: "https://fixture.test/show/1" }],
    has_more: false, errors: [], catalog: "sources", loading: false,
  } }));
  await page.route("**/api/v1/metadata/search?*", route => { pendingSearch = route; });
  await page.route("**/api/v1/resources/collect", route => { attempts++; pendingCollect = route; });
  await page.goto("/discover?tab=cinema");
  await page.getByRole("button", { name: "录入测试", exact: true }).first().click();
  const dialog = page.getByRole("dialog", { name: "录入测试", exact: true });
  await dialog.getByLabel("媒体库", { exact: true }).selectOption("library");
  const before = reads;
  await dialog.getByRole("button", { name: "搜索", exact: true }).click();
  await expect(dialog.getByRole("button", { name: "搜索中…", exact: true })).toBeDisabled();
  await expect.poll(() => !!pendingSearch).toBe(true);
  await pendingSearch!.fulfill({ json: [{ provider: "tmdb", external_id: "501", title: "匹配结果", kind: "tv" }] });
  await dialog.locator(".source-card").filter({ hasText: "匹配结果" }).click();
  expect(reads).toBe(before);
  await dialog.getByRole("button", { name: "录入", exact: true }).click();
  await expect(dialog.getByRole("button", { name: "正在录入…", exact: true })).toBeDisabled();
  await expect.poll(() => !!pendingCollect).toBe(true);
  await pendingCollect!.fulfill({ status: 502, json: { detail: "来源暂时不可用" } });
  await expect(dialog.getByRole("button", { name: "录入", exact: true })).toBeEnabled();
  await expect(page.getByText("来源暂时不可用", { exact: true })).toBeVisible();
  expect(attempts).toBe(1);
  expect(reads).toBe(before);
  pendingCollect = undefined;
  await dialog.getByRole("button", { name: "录入", exact: true }).click();
  await expect.poll(() => !!pendingCollect).toBe(true);
  saved = true;
  await pendingCollect!.fulfill({ json: importWork });
  await expect(page.getByRole("dialog", { name: "作品详情", exact: true })).toBeVisible();
  expect(attempts).toBe(2);
});

test("匹配读取资料不刷新后台列表，保存完成后关闭匹配", async ({ page }) => {
  await mockCommon(page);
  let reads = 0;
  let pendingDetail: Route | undefined, pendingSave: Route | undefined;
  await page.route("**/api/v1/summary", route => { reads++; return route.fulfill({ json: {} }); });
  await page.route("**/api/v1/works?*", route => { reads++; return route.fulfill({ json: [importWork] }); });
  await page.route("**/api/v1/works/imported?*", route => { reads++; return route.fulfill({ json: importWork }); });
  const candidate = { provider: "tmdb", external_id: "501", title: "匹配候选", kind: "tv", seasons: [], episodes: [] };
  await page.route("**/api/v1/metadata/search?*", route => route.fulfill({ json: [candidate] }));
  await page.route("**/api/v1/metadata/tmdb/501?*", route => { pendingDetail = route; });
  await page.route("**/api/v1/metadata/import", route => { pendingSave = route; });
  await page.goto("/");
  await page.getByRole("heading", { name: "录入测试", exact: true }).click();
  const detail = page.getByRole("dialog", { name: "作品详情", exact: true });
  await detail.getByRole("button", { name: "更多", exact: true }).click();
  await page.getByRole("menuitem", { name: "匹配", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "匹配", exact: true });
  const candidateButton = dialog.locator(".candidate").filter({ hasText: "匹配候选" });
  await expect(candidateButton).toBeVisible();
  const before = reads;
  await candidateButton.click();
  await expect(dialog.getByRole("status")).toHaveText("正在获取作品资料…");
  await expect(dialog.getByRole("button", { name: "确认匹配", exact: true })).toBeDisabled();
  await expect.poll(() => !!pendingDetail).toBe(true);
  await pendingDetail!.fulfill({ json: candidate });
  await expect(dialog.getByRole("button", { name: "确认匹配", exact: true })).toBeEnabled();
  expect(reads).toBe(before);
  await dialog.getByRole("button", { name: "确认匹配", exact: true }).click();
  await expect(dialog.getByRole("button", { name: "正在保存…", exact: true })).toBeDisabled();
  await expect.poll(() => !!pendingSave).toBe(true);
  await pendingSave!.fulfill({ json: importWork });
  await expect(dialog).not.toBeVisible();
  await expect(detail).toBeVisible();
});

test("离开页面取消读取，请求超时能重试", async ({ page }) => {
  await mockCommon(page);
  let started = false, cancelled = false;
  page.on("requestfailed", request => {
    if (new URL(request.url()).pathname.endsWith("/works")) cancelled = true;
  });
  await page.route("**/api/v1/works?*", route => { started = true; void route; });
  await page.goto("/");
  await expect.poll(() => started).toBe(true);
  // Navigate through the router so cancellation is caused by query cleanup.
  await page.evaluate(() => document.querySelector<HTMLAnchorElement>('a[href="/history"]')!.click());
  await expect.poll(() => cancelled).toBe(true);

  await page.clock.install();
  await page.evaluate(() => document.querySelector<HTMLAnchorElement>('a[href="/"]')!.click());
  await expect(page.locator(".loading")).toBeVisible();
  await page.clock.fastForward(46000);
  await expect(page.getByText("加载超时，请重试")).toBeVisible();
});

test("操作完成及时关闭弹窗，不等待后台刷新", async ({ page }) => {
  await mockCommon(page);
  let saved = false, slowRefresh = false, unrelatedReads = 0;
  await page.route("**/api/v1/libraries", route => {
    if (route.request().method() === "POST") { saved = true; return route.fulfill({ json: { id: "new" } }); }
    if (saved) { slowRefresh = true; return; }
    return route.fulfill({ json: [] });
  });
  await page.route("**/api/v1/settings", route => route.fulfill({ json: { providers: {}, naming: {}, storage: {}, network: {}, roots: [] } }));
  await page.route("**/api/v1/auth/status", route => {
    unrelatedReads++;
    return route.fulfill({ json: { initialized: true, authenticated: true } });
  });
  await page.goto("/settings");
  await page.getByRole("button", { name: "添加目录", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("媒体库名称", { exact: true }).fill("测试库");
  await dialog.getByPlaceholder("容器内的挂载目录").fill("/media/test");
  const before = unrelatedReads;
  await dialog.getByRole("button", { name: "保存媒体库", exact: true }).click();
  await expect.poll(() => saved && slowRefresh).toBe(true);
  await expect(dialog).not.toBeVisible({ timeout: 2000 });
  expect(unrelatedReads).toBe(before);
});

test("详情使用精简数据并分页渲染大量集数", async ({ page }) => {
  await mockCommon(page);
  const work = { id: "long", title: "长篇作品", kind: "tv", confirmed: true, external_ids: {},
    files: [], mappings: [], file_count: 0, subscriptions: [], seasons: [], total: 123,
    collected: 0, missing: 123, episodes: Array.from({ length: 123 }, (_, n) =>
      ({ id: String(n), season: 1, number: n + 1, title: `第${n + 1}集`, state: "missing" })) };
  let compact = false;
  await page.route("**/api/v1/works?*", route => route.fulfill({ json: [work] }));
  await page.route("**/api/v1/works/long?*", route => {
    compact = new URL(route.request().url()).searchParams.get("compact") === "true";
    return route.fulfill({ json: work });
  });
  await page.goto("/");
  await page.getByRole("heading", { name: "长篇作品", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "作品详情", exact: true });
  await expect(dialog.locator(".episode-grid .episode")).toHaveCount(40);
  expect(compact).toBe(true);
  await dialog.getByRole("button", { name: "下一页", exact: true }).click();
  await expect(dialog.locator(".episode-grid .episode").first()).toContainText("41");
  await dialog.getByRole("button", { name: "下一页", exact: true }).click();
  await dialog.getByRole("button", { name: "下一页", exact: true }).click();
  await expect(dialog.locator(".episode-grid .episode")).toHaveCount(3);
});

test("发现页先显示快来源，稍后补齐慢来源", async ({ page }) => {
  await mockCommon(page);
  let complete = false;
  const items = ["快来源", "慢来源"].map((title, index) => ({ title, kind: "movie",
    rule_id: title, rule_name: title, source: `https://fixture.test/api?ids=${index}` }));
  await page.route("**/api/v1/discover/cinema?*", route => route.fulfill({ json: {
    items: complete ? items : items.slice(0, 1), has_more: false, errors: [], catalog: "sources", loading: !complete,
  } }));
  await page.goto("/discover?tab=cinema");
  await expect(page.locator(".work-card")).toHaveCount(1);
  await expect(page.locator(".work-card")).toContainText("快来源");
  complete = true;
  await expect(page.locator(".work-card")).toHaveCount(2);
  await expect(page.locator(".work-card").last()).toContainText("慢来源");
  await expect(page.getByRole("status")).toHaveCount(0);
});

test("慢海报限制并发，离开页面释放连接", async ({ page }) => {
  await mockCommon(page);
  let images = 0, cancelled = 0, history = false;
  const works = Array.from({ length: 24 }, (_, index) => ({ id: `poster-${index}`, title: `海报作品${index}`,
    poster: `https://fixture.test/${index}.jpg`, kind: "tv", confirmed: true, file_count: 0, total: 0 }));
  await page.route("**/api/v1/works?*", route => route.fulfill({ json: works }));
  await page.route("**/api/v1/image?*", () => { images++; });
  await page.route("**/api/v1/playback/history?*", route => {
    history = true;
    return route.fulfill({ json: { items: [], total: 0, page: 1, page_size: 5 } });
  });
  page.on("requestfailed", request => { if (request.url().includes("/api/v1/image?")) cancelled++; });
  await page.goto("/");
  await expect.poll(() => images).toBe(2);
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  expect(images).toBe(2);
  await page.evaluate(() => document.querySelector<HTMLAnchorElement>('a[href="/history"]')!.click());
  await expect.poll(() => history).toBe(true);
  await expect.poll(() => cancelled).toBe(2);
  await expect(page.getByRole("heading", { name: "暂无观看记录", exact: true })).toBeVisible();
  expect(images).toBe(2);
});
