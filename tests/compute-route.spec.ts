import { test, expect } from "@playwright/test";
import fs from "node:fs";

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

for (const width of [1440, 390])
  test("compute route and icon gutter " + width, async ({ page }) => {
    const dir = "artifacts/local-qa/compute-route/";
    const old = !!process.env.ROUTE_BASELINE;
    if (old)
      await page.route(/\/(assets\/[^?]+)?$/, (r) => {
        const path =
          dir +
          "before/" +
          (new URL(r.request().url()).pathname.slice(1) || "index.html");
        return fs.existsSync(path) ? r.fulfill({ path }) : r.continue();
      });
    await page.setViewportSize({ width, height: 850 });
    const suffix = (old ? "before" : "after") + width + ".png";
    await page.goto("/#settings");
    await page.locator(".map-host").first().click();
    const picker = page.locator(".icon-settings");
    await picker.locator("summary").click();
    await picker.getByLabel("操作系统").selectOption("win");
    await picker.scrollIntoViewIfNeeded();
    const b = (await picker.boundingBox())!;
    if (!old) expect(b.x).toBeGreaterThanOrEqual(15);
    await page.screenshot({
      path: dir + "icon" + suffix,
      clip: {
        x: Math.max(0, width - 756),
        y: Math.max(0, b.y - 30),
        width: Math.min(width, 756),
        height: b.height + 52,
      },
    });
    const model = center();
    const rows: any[] = model.hosts;
    Object.assign(rows[3], {
      name: "树莓派 5",
      transport: "lan",
      path: rows.map((r) => r.node),
      via: rows[2].node,
      status: old ? "indirect" : "online",
      summary: old ? undefined : { ...rows[2].summary, measuredAt: 0 },
    });
    await fixture(page, model);
    await page.reload();
    await page
      .locator(".topology")
      .getByRole("button", { name: "计算中心" })
      .click();
    const host = page.locator(".center .host").filter({ hasText: "树莓派 5" });
    await expect(host).toContainText(
      old ? "局域网直连" : "经 Mac → 工作站 中转",
    );
    if (!old)
      await expect(
        host.getByRole("button", { name: /立即测量/ }),
      ).toBeEnabled();
    await host.screenshot({ path: dir + "route" + suffix });
  });
import { fixture, center } from "./computeFixture";
