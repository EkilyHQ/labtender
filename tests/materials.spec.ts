import { test, expect } from "@playwright/test";
for (const width of [320, 1440]) {
  test(
    "material history and independent estimates " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 850 });
      await page.goto("/");
      await page.getByRole("button", { name: "耗材库", exact: true }).click();
      const rolls = page.locator(".supply");
      await expect(rolls).toHaveCount(9);
      await expect(page.locator("main").getByText(/色带/)).toHaveCount(0);
      await page.getByLabel("耗材类型").selectOption("PETG");
      await expect(rolls).toHaveCount(1);
      await page.getByLabel("耗材类型").selectOption("");
      await expect(page.locator("summary")).toHaveCount(3);
      await page.locator("summary").filter({ hasText: "PLA Basic" }).click();
      await expect(rolls.filter({ hasText: "PLA Basic" }).first()).toBeHidden();
      await page.locator("summary").filter({ hasText: "PLA Basic" }).click();
      const moved = rolls.filter({ hasText: "约 49%" });
      await expect(moved).toContainText("Bambu Lab A1");
      await expect(moved).toContainText("来自 Bambu Lab X2D");
      await expect(moved).toContainText("上次估算");
      await expect(rolls.filter({ hasText: "100%" })).toHaveCount(0);
      expect(await page.evaluate(() => document.body.scrollWidth)).toBe(width);
      await page.getByRole("button", { name: "历史", exact: true }).click();
      await expect(rolls).toHaveCount(1);
      await page.getByRole("button", { name: "有估算" }).click();
      await expect(rolls.filter({ hasText: "约 0%" })).toHaveCount(1);
      await page.getByLabel("搜索耗材").fill("#FEAA43");
      await expect(rolls).toHaveCount(1);
      await page.getByLabel("搜索耗材").fill("no match");
      await expect(page.getByText("没有符合条件的耗材")).toBeVisible();
    },
  );
}
test("materials remain accessible to read-only viewers", async ({ page }) => {
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: false } }),
  );
  await page.route("**/api/v1/materials", (r) =>
    r.fulfill({ json: { items: [] } }),
  );
  await page.goto("/#materials");
  await expect(page.getByText("尚未识别到耗材")).toBeVisible();
  await page.route("**/api/v1/materials", (r) => r.fulfill({ status: 503 }));
  await page.getByLabel("刷新耗材").click();
  await expect(page.getByRole("alert")).toContainText("无法更新");
});
