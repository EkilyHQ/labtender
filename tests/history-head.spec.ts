import { test, expect } from "@playwright/test";
import fs from "node:fs";

for (const width of [1440, 390])
  test("history and fault details " + width, async ({ page }) => {
    const dir = "artifacts/local-qa/history-head/";
    const old = !!process.env.HISTORY_BASELINE;
    if (old)
      await page.route(/\/(assets\/[^?]+)?$/, (r) => {
        const path =
          dir +
          "before/" +
          (new URL(r.request().url()).pathname.slice(1) || "index.html");
        return fs.existsSync(path) ? r.fulfill({ path }) : r.continue();
      });
    await page.setViewportSize({ width, height: 850 });
    await page.addInitScript(() =>
      Object.assign(window, {
        EventSource: class {
          constructor() {
            Object.assign(window, { demoStream: this });
          }
        },
      }),
    );
    const data = await (await page.request.get("/api/v1/overview")).json();
    const device = data.devices.find((d: any) => d.id === "a1");
    Object.assign(device, {
      name: "Bambu Lab A1 · 树莓派 3",
      meshHost: "树莓派 3",
      meshNode: "1".repeat(32),
      meshOnline: true,
      errors: ["HMS 05000100-0002000B"],
      meshQuality: { age: 3, delay: 0.7, gaps: 1, slow: false },
    });
    await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
    await page.route("**/api/v1/print-history?*", async (r) =>
      r.fulfill({
        response: await r.fetch(),
        headers: { "X-Lab-Snapshot": "1797811200" },
      }),
    );
    await page.goto("/#a1");
    const head = page.locator(".printer-head");
    await expect(head).toBeVisible();
    const snap = async (name: string) => {
      if (process.env.HEAD_GALLERY)
        await page.screenshot({
          path: dir + name + width + ".png",
          animations: "disabled",
        });
    };
    await page.waitForTimeout(500);
    await snap(old ? "before" : "after");
    if (old) return;
    await expect(page.locator(".history-sync")).toHaveCount(0);
    await expect(page.locator(".device-alert:visible")).toHaveCount(0);
    await head.getByRole("button", { name: /查看设备提醒/ }).click();
    await expect(page.getByRole("dialog", { name: "设备提醒" })).toContainText(
      "HMS 05000100-0002000B",
    );
    await snap("dialog");
    await page.keyboard.press("Escape");
    await head.getByRole("button", { name: /历史同步详情/ }).click();
    await expect(
      page.getByRole("dialog", { name: "历史同步详情" }).getByText("刷新"),
    ).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
  });
