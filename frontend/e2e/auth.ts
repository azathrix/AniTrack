import { expect, type BrowserContext, type Page } from "@playwright/test";

let cookies: Awaited<ReturnType<BrowserContext["cookies"]>> = [];

export async function authenticate(page: Page) {
  if (cookies.length) await page.context().addCookies(cookies);
  await page.goto("/");
  await expect(page.locator(".auth-form, .app-main")).toBeVisible();
  const password = page.getByLabel("密码", { exact: true });
  if (await password.isVisible()) {
    await password.fill("browser-test-password");
    await page.getByRole("button", { name: /登录|创建账号并继续/ }).click();
  }
  await expect(page.locator(".app-main")).toBeVisible();
  // Reuse this worker's session so UI tests do not exhaust the login rate limit.
  cookies = await page.context().cookies();
}
