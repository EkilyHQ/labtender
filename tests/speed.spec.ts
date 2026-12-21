import { test, expect } from "@playwright/test";
test("speed sends once on release and follows device reports", async ({
  page,
}) => {
  const calls: unknown[] = [];
  await page.addInitScript(() => {
    Object.assign(window, {
      EventSource: class {
        constructor() {
          Object.assign(window, { events: this });
        }
      },
    });
  });
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    data.demo = false;
    await page.evaluate(
      (data) => Object.assign(window, { fixture: data }) && true,
      data,
    );
    await r.fulfill({ json: data });
  });
  await page.route("**/api/v1/devices/*/live", (r) => r.abort());
  await page.route("**/manage/**", (r) => {
    if (new URL(r.request().url()).pathname === "/manage/chat") {
      expect(r.request().method()).toBe("GET");
      return r.fulfill({ json: { enabled: false } });
    }
    if (new URL(r.request().url()).pathname === "/manage/history-links/costs") {
      expect(r.request().method()).toBe("GET");
      return r.fulfill({ json: {} });
    }
    expect(r.request().url()).toMatch(/\/manage\/speed$/);
    expect(r.request().headers()["x-labtender"]).toBe("manage");
    calls.push(r.request().postDataJSON());
    return r.fulfill({ status: calls.length === 2 ? 403 : 202, json: {} });
  });
  await page.goto("/#a1");
  const slider = page.getByRole("slider", { name: "打印速度" });
  await expect(slider).toHaveAttribute("aria-valuetext", "标准 100%");
  await slider.scrollIntoViewIfNeeded();
  const b = (await slider.boundingBox())!;
  const move = (x: number) => page.mouse.move(b.x + b.width * x, b.y + 20);
  await move(0.35);
  await page.mouse.down();
  await move(0.88);
  await move(0.62);
  expect(calls).toEqual([]);
  await page.mouse.up();
  await expect(slider).toBeDisabled();
  const spinner = slider.locator(".chosen .spin");
  await expect(spinner).toBeVisible();
  await expect(page.locator(".speed-control [role=status]")).toBeEmpty();
  expect((await slider.boundingBox())!.height).toBe(b.height);
  await page.mouse.click(b.x + 12, b.y + 20);
  await page.keyboard.press("Home");
  await expect(spinner).toBeVisible();
  await expect(slider).toHaveAttribute("aria-valuenow", "2");
  expect(calls).toEqual([{ id: "a1", jobId: "sample", previous: 2, level: 3 }]);
  const update = (state: string) =>
    page.evaluate((state) => {
      const { events, fixture } = window as any;
      const d = fixture.devices[0];
      d.state = state;
      d.readings.speed = { mode: "运动", percent: 124 };
      fixture.timestamp++;
      events.onmessage({ data: JSON.stringify(fixture) });
    }, state);
  await update("RUNNING");
  await expect(spinner).toHaveCount(0);
  await expect(slider).toBeEnabled();
  await expect(slider).toHaveAttribute("aria-valuenow", "3");
  await slider.press("ArrowRight");
  await expect(page.getByText("当前连接没有控制权限")).toBeVisible();
  await expect(slider).toHaveAttribute("aria-valuenow", "3");
  await page.clock.install();
  await slider.click({ position: { x: 18, y: 20 } });
  await expect(slider).toHaveAttribute("aria-busy", "true");
  await page.clock.fastForward(11000);
  await expect(page.getByText("设备未确认，请核对打印速度")).toBeVisible();
  await expect(slider).toBeEnabled();
  await expect(spinner).toHaveCount(0);
  expect(calls.slice(1)).toEqual(
    [4, 1].map((level) => ({ id: "a1", jobId: "sample", previous: 3, level })),
  );
  await update("PAUSE");
  await expect(slider).toHaveCount(0);
});
