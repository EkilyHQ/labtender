import { test, expect } from "@playwright/test";
for (const width of [1360, 390])
  test("history cost " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 950 });
    await page.route("**/api/v1/access", (r) =>
      r.fulfill({ json: { manage: true } }),
    );
    await page.route("**/manage/history-links/costs?*", (r) => {
      const ids = new URL(r.request().url()).searchParams
        .get("ids")!
        .split(",");
      return r.fulfill({
        json: { [ids[0]]: { amount: 0.19, partial: false } },
      });
    });
    await page.goto("/#a1");
    const row = page.locator(".past").first();
    if (process.env.PHASE !== "old")
      await expect(row).toContainText("约 ¥0.19");
    const dir =
      "artifacts/local-qa/deploy-0304/cost/" + process.env.PHASE + width;
    if (process.env.PHASE) await row.screenshot({ path: dir + "row.png" });
    await row.locator(".history-line").click();
    if (process.env.PHASE !== "old")
      await expect(page.getByRole("dialog")).toContainText("耗材成本估算");
    if (process.env.PHASE)
      await page.getByRole("dialog").screenshot({ path: dir + "detail.png" });
  });
for (const width of [1360, 390])
  test("derived estimate stays labelled " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 960 });
    await page.route("**/api/v1/access", (r) =>
      r.fulfill({ json: { manage: true } }),
    );
    await page.route("**/manage/history-links/costs?*", (r) => {
      const ids = new URL(r.request().url()).searchParams
        .get("ids")!
        .split(",");
      return r.fulfill({
        json: {
          [ids[0]]: { amount: 0.10646, partial: false, inferred: true },
          [ids[1]]: { amount: 0.3, partial: true, inferred: true },
        },
      });
    });
    await page.goto("/#a1");
    const row = page.locator(".past").first();
    await expect(row).toContainText("推断 约 ¥0.11");
    await expect(page.locator(".past").nth(2)).toContainText(
      "部分 推断 约 ¥0.30",
    );
    const dir = "artifacts/local-qa/deploy-0309/" + width;
    if (process.env.PHASE) await row.screenshot({ path: dir + "row.png" });
    await row.locator(".history-line").click();
    await expect(page.getByRole("dialog")).toContainText("推断 约 ¥0.11");
    if (process.env.PHASE)
      await page.getByRole("dialog").screenshot({ path: dir + "detail.png" });
  });
