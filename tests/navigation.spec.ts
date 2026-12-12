import { test, expect } from "@playwright/test";

test("settings tabs support arrows and preserve drafts without replaying page motion", async ({
  page,
}) => {
  await page.goto("/#settings");
  const devices = page.getByRole("tab", { name: "设备管理" });
  const appearance = page.getByRole("tab", { name: "看板外观" });
  await page.getByRole("button", { name: "添加设备" }).click();
  await page.getByLabel("设备名称").fill("未保存的设备");
  await devices.focus();
  await page.keyboard.press("ArrowRight");
  const nodes = page.getByRole("tab", { name: "节点管理" });
  await expect(nodes).toBeFocused();
  await nodes.press("ArrowRight");
  await expect(appearance).toBeFocused();
  await expect(appearance).toHaveAttribute("aria-selected", "true");
  const title = page.getByLabel("看板名称");
  await expect(title).toBeEnabled();
  await title.fill("未保存的外观");
  await appearance.press("Home");
  await expect(page.getByLabel("设备名称")).toHaveValue("未保存的设备");
  await devices.press("End");
  await expect(title).toHaveValue("未保存的外观");
  await expect(page.locator("#panel-2")).toHaveCSS(
    "animation-name",
    "reveal-panel",
  );
  await page.evaluate(() => {
    document
      .querySelector("main .content")!
      .setAttribute("data-test-stable", "true");
  });
  const stamp = await page.locator(".live").innerText();
  await expect(page.locator(".live")).not.toHaveText(stamp, { timeout: 7000 });
  await expect(page.locator("main .content")).toHaveAttribute(
    "data-test-stable",
    "true",
  );
  await expect(title).toHaveValue("未保存的外观");
});

test("mobile device selection and reduced motion", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 320, height: 760 });
  await page.route("**/manage/devices", (route) =>
    route.fulfill({
      json: {
        version: "demo",
        devices: [
          {
            id: "a",
            model: "A1",
            name: "A1",
            host: "192.168.1.1",
            online: true,
            enabled: true,
          },
          {
            id: "mill",
            model: "Makera CNC",
            name: "Mill",
            host: "192.168.1.2",
            enabled: true,
          },
        ],
      },
    }),
  );
  await page.goto("/#settings");
  const mill = page.getByRole("button", { name: /Mill/ });
  await mill.click();
  await expect(page.getByLabel("设备名称")).toHaveValue("Mill");
  await expect(page.getByText("访问码")).toHaveCount(0);
  await expect(page.locator("main .content")).toHaveCSS(
    "animation-name",
    "none",
  );
  await expect(page.locator(".editor form")).toHaveCSS(
    "animation-name",
    "none",
  );
  await page.getByRole("button", { name: "设备列表" }).click();
  await expect(mill).toBeFocused();
  await page.getByRole("tab", { name: "看板外观" }).click();
  await expect(page.locator("#panel-2")).toHaveCSS("animation-name", "none");
  expect(await page.evaluate(() => document.body.scrollWidth)).toBe(320);
});
