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
  await page.goto("/#a1");
  const toggle = page.getByRole("switch", { name: "机内灯" });
  await expect(toggle).toHaveAttribute("aria-checked", "true");
  await toggle.click();
  await expect(toggle).toBeDisabled();
  await expect(toggle).toHaveAttribute("aria-checked", "true");
  await page.evaluate(() => {
    const { testData, testEvents } = window as any;
    testData.devices[0].readings.lights.chamber_light = "关";
    testData.timestamp += 1;
    testEvents.onmessage({ data: JSON.stringify(testData) });
  });
  await expect(toggle).toBeEnabled();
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
  await expect(page.getByRole("switch")).toHaveCount(0);
});
