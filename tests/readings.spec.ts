import { test, expect } from "@playwright/test";
for (const width of [320, 1440]) {
  test("machine readings and speed " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 840 });
    await page.goto("/");
    await expect(page.locator(".progress .speed-mode")).toHaveText("标准 100%");
    await page.locator(".device").first().click();
    await expect(page.locator(".task-progress .speed-mode")).toHaveText(
      "标准 100%",
    );
    const panel = page.locator(".readings");
    await panel.locator("button").click();
    await expect(panel.getByText("模型冷却")).toBeVisible();
    await expect(panel).not.toContainText("% RH");
    await expect(panel).not.toContainText("辅助冷却");
    await page.goto("/#x2d");
    await expect(panel.locator("button")).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    await panel.locator("button").click();
    await expect(panel.getByText(/37% RH/)).toBeVisible();
    await expect(panel).toContainText("喷嘴 2");
    await expect(panel).toContainText("辅助冷却");
    expect(await page.evaluate(() => document.body.scrollWidth)).toBe(width);
  });
}
