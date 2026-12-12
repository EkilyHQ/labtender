import { test, expect } from "@playwright/test";
for (const width of [320, 740, 741, 961, 1268, 1440, 1680]) {
  test("machine readings and speed " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 840 });
    await page.goto("/");
    await expect(page.locator(".progress .speed-mode")).toHaveText("标准 100%");
    await page.locator(".device").first().click();
    await expect(page.locator(".task-progress .speed-mode")).toHaveText(
      "标准 100%",
    );
    const panel = page.locator(".temperature-card .readings");
    const camera = page.locator(".camera");
    const task = page.locator(".task-list");
    const layout = () =>
      page.evaluate(() =>
        [
          ".camera",
          ".task-list",
          ".readings",
          ".temps",
          ".temperature-card",
          ".filament",
        ].map((selector) => {
          const r = document.querySelector(selector)!.getBoundingClientRect();
          return {
            left: r.left + scrollX,
            top: r.top + scrollY,
            width: r.width,
            bottom: r.bottom + scrollY,
          };
        }),
      );
    await expect(task.locator(".past")).toHaveCount(3);
    await expect(camera).toBeVisible();
    await expect(page.locator(".temp-label").first()).toContainText(
      "硬化钢 0.4 mm",
    );
    await expect(page.locator(".camera-meta")).toContainText("1080p");
    await page.evaluate(() =>
      Promise.all(
        document
          .getAnimations()
          .filter((a) => a.effect?.getTiming().iterations === 1)
          .map((a) => a.finished.catch(() => {})),
      ),
    );
    const checkLayout = async () => {
      const [camera, jobs, readings, temps, temperatures, materials] =
        await layout();
      expect(temperatures.left).toBe(camera.left);
      expect(temperatures.width).toBe(camera.width);
      expect(materials.left).toBe(camera.left);
      expect(materials.top).toBeGreaterThan(temperatures.bottom);
      expect(readings.top).toBeGreaterThan(temps.bottom);
      if (width > 740) {
        expect(camera.left).toBeGreaterThan(jobs.left + jobs.width);
        expect(camera.top).toBe(jobs.top);
        expect(temperatures.top).toBeGreaterThan(camera.bottom);
      } else {
        expect(jobs.left).toBe(camera.left);
        expect(jobs.width).toBe(camera.width);
        expect(jobs.top).toBeGreaterThan(camera.bottom);
        expect(temperatures.top).toBeGreaterThan(jobs.bottom);
      }
    };
    await checkLayout();
    await expect(page.getByText("设备参数")).toHaveCount(0);
    await expect(panel).not.toContainText("Wi-Fi");
    await expect(panel).not.toContainText("硬化钢");
    await expect(panel).not.toContainText("打印中");
    await expect(panel.getByText("模型冷却")).toBeVisible();
    await expect(panel).not.toContainText("% RH");
    await expect(panel).not.toContainText("辅助冷却");
    await page.goto("/#x2d");
    await expect(panel.getByText(/37% RH/)).toBeVisible();
    await expect(panel).not.toContainText("喷嘴");
    await expect(panel).toContainText("辅助冷却");
    await checkLayout();
    expect(await page.evaluate(() => document.body.scrollWidth)).toBe(width);
  });
}

test("signal, matching nozzle specs and camera toolbar", async ({ page }) => {
  await page.route("**/api/v1/events", (r) => r.abort());
  await page.route("**/api/v1/overview", async (r) => {
    const d = await (await r.fetch()).json();
    const [a, x] = d.devices;
    a.readings.wifiDbm = -80;
    x.readings.wifiDbm = -51;
    x.readings.nozzles = [
      { index: 1, diameter: 0.6, material: "硬化钢" },
      { index: 0, diameter: 0.4, material: "不锈钢" },
    ];
    x.readings.lights = { chamber_light: "关", work_light: "闪烁" };
    Object.assign(x.temperatures, { tool1: [220, 220], tool0: [25, 0] });
    await r.fulfill({ json: d });
  });
  await page.goto("/#x2d");
  await expect(page.locator(".entry .signal")).toHaveCount(2);
  await expect(page.getByTitle("Wi-Fi -51 dBm")).toBeVisible();
  await expect(page.getByTitle("Wi-Fi -80 dBm")).toBeVisible();
  await expect(page.locator(".signal svg:last-child")).toHaveCount(2);
  await expect(page.locator(".temperature-card h3")).toHaveCount(0);
  await expect(page.locator(".temp-label")).toHaveText([
    /喷嘴 1\s*不锈钢 0.4 mm/,
    /喷嘴 2\s*硬化钢 0.6 mm/,
    "热床",
    "腔体",
  ]);
  const toolbar = page.locator(".camera-toolbar");
  await expect(toolbar).toContainText("机内灯 关");
  await expect(toolbar).not.toContainText("工作灯");
  await expect(page.getByRole("switch", { name: "机内灯" })).toBeVisible();
  await expect(toolbar).toContainText("1080p");
  // Allow for wider system fonts in the 285px desktop column.
  await page.addStyleTag({
    content: ".camera-meta span { letter-spacing: 0.045em; }",
  });
  for (const width of [1268, 961, 700, 390, 320]) {
    await page.setViewportSize({ width, height: 820 });
    await expect(toolbar.getByTitle("全屏查看")).toBeVisible();
    const bounds = await page.locator(".camera").evaluate((camera) => {
      const rect = (selector: string) =>
        camera.querySelector(selector)!.getBoundingClientRect();
      const frame = rect(".frame"),
        bar = rect(".camera-toolbar"),
        icon = rect(".camera-toolbar .icon");
      const items = Array.from(
        camera.querySelectorAll(".camera-meta span"),
        (el) => el.getBoundingClientRect(),
      );
      return {
        overlay: Math.abs(bar.top - frame.top) < 1 && bar.bottom < frame.bottom,
        clear: items.every(
          (item) =>
            item.left >= frame.left &&
            item.right < icon.left &&
            item.bottom <= bar.bottom,
        ),
        lines: new Set(items.map((item) => Math.round(item.top))).size,
        overflow: camera.scrollWidth > camera.clientWidth,
      };
    });
    expect(bounds, "Camera overlay at viewport width " + width).toEqual({
      overlay: true,
      clear: true,
      lines: 1,
      overflow: false,
    });
    expect(await page.evaluate(() => document.body.scrollWidth)).toBe(width);
  }
});
