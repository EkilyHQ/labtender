import { test, expect } from "@playwright/test";
test("browser alerts and planned pause", async ({ page }) => {
  const data = await (await page.request.get("/api/v1/overview")).json();
  const printer = data.devices.find((d: any) => d.id === "a1");
  printer.nextPause = { layer: 180, minutes: 13 };
  printer.state = "RUNNING";
  await page.addInitScript(() => {
    Object.defineProperty(window, "EventSource", {
      value: class {
        constructor() {
          (window as any).stream = this;
        }
      },
    });
    const original = OscillatorNode.prototype.start;
    (window as any).notes = [];
    OscillatorNode.prototype.start = function (t) {
      (window as any).notes.push(this.frequency.value);
      original.call(this, t);
    };
  });
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.goto("/#a1");
  const button = page.getByRole("switch", { name: "浏览器提醒" });
  await expect(button).toHaveAttribute("aria-checked", "false");
  await expect(page.locator(".task-card .notice")).toContainText(
    "距暂停 约 13 分钟 · 第 180 层",
  );
  const rail = page.locator(".task-line .layer-slider");
  await expect(rail.locator(".pause-mark")).toHaveText("180");
  await expect(rail.locator(".color-track .live-thumb")).toBeVisible();
  await button.click();
  const change = async (state: string) => {
    printer.state = state;
    data.timestamp++;
    await page.evaluate(
      (x) => (window as any).stream.onmessage({ data: JSON.stringify(x) }),
      data,
    );
  };
  await change("PAUSE");
  await change("PAUSE");
  await change("RUNNING");
  await change("FINISH");
  await expect
    .poll(() => page.evaluate(() => (window as any).notes))
    .toEqual([784, 523, 523, 659, 784]);
  await page.reload();
  await expect(button).toHaveAttribute("aria-checked", "true");
  await button.click();
  await change("RUNNING");
  await change("PAUSE");
  expect(await page.evaluate(() => (window as any).notes)).toEqual([]);
});
