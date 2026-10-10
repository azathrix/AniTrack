import { test, expect } from "@playwright/test";

test("已完结追番可以取消并移至已取消", async ({ page }) => {
  const item = {
    id: "completed-follow", kind: "kazumi", work_id: "completed-work", season: 1,
    enabled: false, completed: true, cancelled: false, schedule_kind: "daily", timezone: "Asia/Hong_Kong",
    season_collected: 12, season_total: 12, next_check: null,
    work: { id: "completed-work", title: "已完结作品", collected: 12, total: 12 },
  };
  const mutations: string[] = [];
  await page.route("**/api/v1/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (path.endsWith("/auth/status")) return route.fulfill({ json: { initialized: true, authenticated: true } });
    if (path.endsWith("/subscriptions/completed-follow/cancel") && request.method() === "POST") {
      mutations.push("cancel");
      item.cancelled = true;
      return route.fulfill({ json: { ok: true } });
    }
    if (path.endsWith("/subscriptions")) return route.fulfill({ json: [item] });
    return route.fulfill({ json: {} });
  });
  await page.goto("/subscriptions");
  await page.getByRole("button", { name: "已完结", exact: true }).click();
  const card = page.locator(".subscription-card");
  await expect(card.getByRole("button", { name: "立即检查", exact: true })).toBeDisabled();
  await card.getByRole("button", { name: "取消追番", exact: true }).click();
  await expect(card).toHaveCount(0);
  await page.getByRole("button", { name: "已取消", exact: true }).click();
  await expect(card).toContainText("已完结作品");
  await expect(card.locator(".badge")).toHaveText("已取消");
  await expect(card.getByRole("button", { name: "恢复追番", exact: true })).toHaveCount(0);
  await page.reload();
  await page.getByRole("button", { name: "已完结", exact: true }).click();
  await expect(card).toHaveCount(0);
  await page.getByRole("button", { name: "已取消", exact: true }).click();
  await expect(card).toContainText("已完结作品");
  expect(mutations).toEqual(["cancel"]);
});
