import { test, expect } from "@playwright/test";
for (const width of [320, 390, 1360]) {
  test("dashboard " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 840 });
    await page.goto("/");
    await expect(page.locator(".device")).toHaveCount(2);
    await expect(page.getByText("68%")).toBeVisible();
    await page.locator(".device").last().click();
    await expect(page.getByRole("dialog")).toContainText("余量未知");
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "切换主题" }).click();
    await expect(page.locator(".shell")).toHaveClass(/dark/);
    expect(
      await page.evaluate(() => document.body.scrollWidth),
    ).toBeLessThanOrEqual(width);
    const ts = await page.locator(".live").textContent();
    await expect(page.locator(".live")).not.toHaveText(ts!, { timeout: 7000 });
  });
}
test("empty and failed connection", async ({ page }) => {
  await page.route("**/api/v1/events", (r) => r.abort());
  await page.route("**/api/v1/overview", async (r) => {
    const response = await r.fetch();
    await r.fulfill({ json: { ...(await response.json()), devices: [] } });
  });
  await page.goto("/");
  await expect(page.getByText("还没有配置打印机")).toBeVisible();
  await page.route("**/api/v1/overview", (r) => r.abort());
  await page.reload();
  await expect(page.getByRole("alert")).toBeVisible();
});
