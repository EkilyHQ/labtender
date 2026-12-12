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

test("saved slices load only for an expanded print and offer the original", async ({
  page,
}) => {
  let reads = 0;
  await page.route("**/print-history?*", async (route) => {
    const data = await (await route.fetch()).json();
    data.items.find((r: { open: boolean }) => !r.open).archived = true;
    await route.fulfill({ json: data });
  });
  await page.route("**/print-history/*/archive**", async (route) => {
    const part = route.request().url().split("/archive")[1];
    if (!part) reads++;
    if (part === "/download")
      return route.fulfill({
        headers: {
          "Content-Disposition":
            "attachment; filename*=UTF-8''" +
            encodeURIComponent("收纳盒底座.gcode.3mf"),
        },
        body: "test",
      });
    await route.fulfill({
      response: await route.fetch({
        url: new URL("/api/v1/devices/a1/job/sample" + part, page.url()).href,
      }),
    });
  });
  await page.goto("/#a1");
  const first = page.locator(".past").first();
  await expect(first).toBeVisible();
  expect(reads).toBe(0);
  await first.locator("summary").click();
  await expect(first.getByAltText("归档切片预览")).toBeVisible();
  await first.getByRole("button", { name: "逐层路径" }).click();
  await expect(first.getByLabel("预览层")).toHaveValue("200");
  const download = page.waitForEvent("download");
  await first.getByRole("link", { name: "下载原文件" }).click();
  expect((await download).suggestedFilename()).toBe("收纳盒底座.gcode.3mf");
  await first.locator("summary").click();
  await expect(first.locator(".job")).toHaveCount(0);
  expect(reads).toBe(1);
});
