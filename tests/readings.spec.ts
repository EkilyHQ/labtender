import { test, expect } from "@playwright/test";
for (const width of [320, 961, 1268, 1440, 1680]) {
  test("machine readings and speed " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 840 });
    await page.goto("/");
    await expect(page.locator(".progress .speed-mode")).toHaveText("标准 100%");
    await page.locator(".device").first().click();
    await expect(page.locator(".task-progress .speed-mode")).toHaveText(
      "标准 100%",
    );
    const panel = page.locator(".readings");
    const camera = page.locator(".camera");
    const task = page.locator(".task-list");
    const layout = () =>
      page.evaluate(() =>
        [".camera", ".task-list", ".readings", ".stack .temps"].map(
          (selector) => {
            const r = document.querySelector(selector)!.getBoundingClientRect();
            return {
              left: r.left + scrollX,
              top: r.top + scrollY,
              width: r.width,
              bottom: r.bottom + scrollY,
            };
          },
        ),
      );
    await expect(task.locator(".past")).toHaveCount(3);
    await expect(camera).toBeVisible();
    await page.evaluate(() =>
      Promise.all(
        document
          .getAnimations()
          .filter((a) => a.effect?.getTiming().iterations === 1)
          .map((a) => a.finished.catch(() => {})),
      ),
    );
    const [frame, jobs, readings, temps] = await layout();
    expect(jobs.left).toBe(frame.left);
    expect(jobs.width).toBe(frame.width);
    expect(jobs.top).toBeGreaterThan(frame.bottom);
    expect(readings.top).toBeGreaterThan(temps.bottom);
    if (width > 740)
      expect(readings.left).toBeGreaterThan(frame.left + frame.width);
    else expect(temps.top).toBeGreaterThan(jobs.bottom);
    const fans = panel.getByRole("button", { name: "风扇档位" });
    await fans.click();
    await panel.getByRole("button", { name: "网络与维护" }).click();
    await expect(fans).toHaveAttribute("aria-expanded", "true");
    await expect(panel.getByText("Wi-Fi", { exact: true })).toBeVisible();
    expect((await layout()).slice(0, 2)).toEqual([frame, jobs]);
    await expect(panel.getByText("打印阶段")).toBeHidden();
    await expect(panel.getByText("模型冷却")).toBeVisible();
    await expect(panel).not.toContainText("% RH");
    await expect(panel).not.toContainText("辅助冷却");
    await page.goto("/#x2d");
    await expect(fans).toHaveAttribute("aria-expanded", "false");
    await panel.getByRole("button", { name: "供料系统" }).click();
    await expect(panel.getByText(/37% RH/)).toBeVisible();
    await expect(panel).toContainText("喷嘴 2");
    await expect(panel).toContainText("辅助冷却");
    expect(await page.evaluate(() => document.body.scrollWidth)).toBe(width);
  });
}
