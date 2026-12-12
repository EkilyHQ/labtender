import { test, expect } from "@playwright/test";
for (const width of [320, 1440])
  test(
    "one expandable list of live and previous prints " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 850 });
      await page.goto("/#a1");
      const list = page.locator(".task-list");
      const rows = list.locator("ul > li");
      await expect(rows).toHaveCount(4);
      await expect(rows.first()).toContainText("Gridfinity");
      await expect(rows.nth(1)).toContainText("收纳盒底座");
      const failed = rows.nth(2);
      await expect(failed.locator(".more")).toBeHidden();
      await failed.locator("summary").click();
      await expect(failed.locator(".more")).toContainText("打印失败");
      await expect(failed.locator(".more")).toContainText("首次记录");
      expect(
        await page.evaluate(() => document.body.scrollWidth),
      ).toBeLessThanOrEqual(width);
      await page.goto("/#x2d");
      await expect(rows).toHaveCount(1);
      await expect(rows.first()).toContainText("线材架");
    },
  );
test("history outage preserves live task and retries", async ({ page }) => {
  await page.route("**/print-history?*", (r) => r.fulfill({ status: 503 }));
  await page.goto("/#a1");
  await expect(page.locator(".task-list [role=alert]")).toBeVisible();
  await expect(page.locator(".task-line")).toBeVisible();
  await page.unroute("**/print-history?*");
  await page.locator(".task-list [role=alert] button").click();
  await expect(page.locator(".past")).toHaveCount(3);
});
