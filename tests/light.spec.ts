import { test, expect } from "@playwright/test";
test("chamber light waits for actual device state and never retries", async ({
  page,
}) => {
  const requests: unknown[] = [];
  await page.addInitScript(() => {
    class Events {
      constructor() {
        Object.assign(window, { testEvents: this });
      }
    }
    Object.assign(window, { EventSource: Events });
  });
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    data.demo = false;
    await page.evaluate(
      (data) => Object.assign(window, { testData: data }) && undefined,
      data,
    );
    await r.fulfill({ json: data });
  });
  await page.route("**/api/v1/devices/*/live", (r) => r.abort());
  await page.route("**/manage/light", async (r) => {
    requests.push(r.request().postDataJSON());
    await r.fulfill({ status: requests.length === 1 ? 202 : 409, json: {} });
  });
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/#a1");
  const toggle = page.getByRole("switch", { name: "机内灯" });
  await expect(toggle).toHaveAttribute("aria-checked", "true");
  await expect(toggle.locator(".device-name")).toContainText("A1");
  await expect(toggle.locator(".state")).toHaveText("开");
  await expect(toggle.locator("strong")).toHaveCSS("color", "rgb(23, 32, 54)");
  await toggle.locator(".lamp").click();
  await expect(toggle).toBeDisabled();
  await expect(toggle).toHaveAttribute("aria-checked", "true");
  await page.evaluate(() => {
    const { testData, testEvents } = window as any;
    testData.devices[0].readings.lights.chamber_light = "关";
    testData.timestamp += 1;
    testEvents.onmessage({ data: JSON.stringify(testData) });
  });
  await expect(toggle).toBeEnabled();
  await expect(toggle.locator(".state")).toHaveText("关");
  await expect(toggle).toHaveAttribute("aria-checked", "false");
  await toggle.click();
  await expect(toggle).toContainText("未能切换");
  await expect(toggle).toHaveAttribute("aria-checked", "false");
  expect(requests).toEqual([
    { id: "a1", on: false },
    { id: "a1", on: true },
  ]);
});
test("read-only viewers don't get a light switch", async ({ page }) => {
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: false } }),
  );
  await page.goto("/#a1");
  await expect(page.locator(".camera-toolbar")).toBeVisible();
  await expect(page.getByRole("switch", {name: /机内灯|提示音/})).toHaveCount(0);
  await expect(page.getByRole("switch", {name: "浏览器提醒"})).toBeVisible();
});

test("prompt sound is separate from light, follows confirmed telemetry and hides without support", async ({
  page,
}) => {
  const calls: unknown[] = [];
  await page.addInitScript(() => {
    class Events {
      constructor() {
        Object.assign(window, { testEvents: this });
      }
    }
    Object.assign(window, { EventSource: Events });
  });
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    data.demo = false;
    await page.evaluate((data) => {
      Object.assign(window, { testData: data });
    }, data);
    await r.fulfill({ json: data });
  });
  await page.route("**/api/v1/devices/*/live", (r) => r.abort());
  await page.route("**/manage/**", async (r) => {
    if (new URL(r.request().url()).pathname === "/manage/chat") {
      expect(r.request().method()).toBe("GET");
      return r.fulfill({ json: { enabled: false } });
    }
    if (new URL(r.request().url()).pathname === "/manage/history-links/costs") {
      expect(r.request().method()).toBe("GET");
      return r.fulfill({ json: {} });
    }
    expect(r.request().url()).toMatch(/\/manage\/sound$/);
    expect(r.request().headers()["x-labtender"]).toBe("manage");
    calls.push(r.request().postDataJSON());
    return r.fulfill({ status: calls.length === 2 ? 403 : 202, json: {} });
  });
  await page.goto("/#a1");
  const sound = page.getByRole("switch", { name: "提示音" });
  const light = page.getByRole("switch", { name: "机内灯" });
  await expect(sound).toHaveAttribute("aria-checked", "false");
  await expect(sound.locator(".state")).toHaveText("关");
  for (const width of [1237, 961, 390, 320]) {
    await page.setViewportSize({ width, height: 778 });
    const left = await light.boundingBox(),
      right = await sound.boundingBox();
    expect(right!.x).toBeGreaterThan(left!.x + left!.width);
    expect(right!.y).toBeCloseTo(left!.y);
    expect(right!.x + right!.width).toBeLessThanOrEqual(width);
  }
  await sound.click();
  await expect(sound).toBeDisabled();
  await expect(light).toBeEnabled();
  await expect(sound).toHaveAttribute("aria-checked", "false");
  await expect(sound).toContainText("等待设备确认");
  async function state(on: boolean | null) {
    await page.evaluate((on) => {
      const { testData, testEvents } = window as any;
      const d = testData.devices[0];
      if (on === null) delete d.readings.promptSound;
      else d.readings.promptSound = on;
      testData.timestamp++;
      testEvents.onmessage({ data: JSON.stringify(testData) });
    }, on);
  }
  await state(true);
  await expect(sound).toBeEnabled();
  await expect(sound.locator(".state")).toHaveText("开");
  await sound.press("Space");
  await expect(sound).toContainText("没有设备控制权限");
  await expect(sound).toHaveAttribute("aria-checked", "true");
  await expect(light.locator(".state")).toHaveText("开");
  await state(null);
  await expect(sound).toHaveCount(0);
  await expect(light).toBeEnabled();
  expect(calls).toEqual([
    { id: "a1", on: true },
    { id: "a1", on: false },
  ]);
});

test("prompt sound never retries on a missing confirmation", async ({
  page,
}) => {
  let calls = 0;
  // Keep the 10s acknowledgement timeout separate from the 12s stale feed.
  const start = Date.now();
  await page.clock.install({ time: start });
  await page.clock.pauseAt(start + 60000);
  await page.addInitScript(() =>
    Object.assign(window, {
      EventSource: class {
        close() {}
      },
    }),
  );
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    await r.fulfill({ json: { ...data, demo: false } });
  });
  await page.route("**/api/v1/devices/*/live", (r) => r.abort());
  await page.route("**/manage/sound", (r) => {
    calls++;
    return r.fulfill({ status: 202, json: { pending: true } });
  });
  await page.goto("/#a1");
  await page.clock.runFor(400); // Bootstrap without a first event before testing the command timeout.
  const sound = page.getByRole("switch", { name: "提示音" });
  await sound.click();
  await expect(sound).toBeDisabled();
  await expect.poll(() => calls).toBe(1);
  await page.clock.fastForward(11000);
  await expect(sound).toContainText("设备未确认");
  await expect(sound).toHaveAttribute("aria-checked", "false");
  await expect(sound).toBeEnabled();
  expect(calls).toBe(1);
});
