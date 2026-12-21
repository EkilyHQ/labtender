import { test, expect } from "@playwright/test";
import fs from "node:fs";

for (const width of [1440, 390])
  test("stable device sync badge " + width, async ({ page }) => {
    const dir = "artifacts/local-qa/sync-badge/";
    const old = !!process.env.SYNC_BASELINE;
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
      meshQuality: { age: 3, delay: 0.7, gaps: 1, slow: false },
    });
    await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
    await page.goto("/#a1");
    const head = page.locator(".printer-head");
    await expect(head).toBeVisible();
    const snap = async (name: string) => {
      if (process.env.SYNC_GALLERY)
        await page.screenshot({
          path: dir + name + width + ".png",
          animations: "disabled",
        });
    };
    await page.waitForTimeout(500);
    await snap(old ? "before" : "after");
    if (old) return;
    const chip = head.locator('.sync-chip[aria-label^="设备"]');
    const bounds = () =>
      page
        .locator(".printer-page .content")
        .first()
        .evaluate((e) => e.getBoundingClientRect().top);
    const top = await bounds();
    await chip.click();
    const dialog = page.getByRole("dialog", { name: "设备同步详情" });
    await expect(dialog).toContainText("最近传输约 0.7 秒");
    await expect(dialog).not.toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
    await snap("dialog");
    async function update(quality: any) {
      device.meshQuality = quality;
      data.timestamp++;
      await page.evaluate(
        (d) =>
          (window as any).demoStream.onmessage({ data: JSON.stringify(d) }),
        data,
      );
    }
    await update({ slow: true, age: 13, delay: 3, gaps: 2 });
    await expect(dialog).toContainText("13 秒前更新");
    await page.keyboard.press("Escape");
    await expect(chip).toBeFocused();
    await expect(chip).toHaveText("较慢");
    expect(await bounds()).toBe(top);
    await update(undefined);
    await expect(chip).toHaveText("待更新");
    expect(await bounds()).toBe(top);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
  });
