import { test, expect } from "@playwright/test";
for (const width of [1280, 390])
  test("single-layer path replay " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    let body = "M83\nF0\nL\nZ0.2\nG1 X28 Y28\nG1 X228 Y28 E1\nL\nZ0.4\n";
    for (let i = 0; i < 80; i++) {
      const r = 100 - i;
      body += "G1 X" + (128 - r) + " Y" + (128 - r) + "\n";
      for (const [x, y] of [
        [1, -1],
        [1, 1],
        [-1, 1],
        [-1, -1],
      ])
        body += "G1 X" + (128 + x * r) + " Y" + (128 + y * r) + " E1\n";
    }
    await page.route("**/job/sample/paths", (r) => r.fulfill({ body }));
    await page.goto("/");
    await page.locator(".device").first().click();
    await page.locator("button.task-line").click();
    await expect(page.getByLabel("预览层")).toHaveValue("2");
    await page.getByLabel("单层").check();
    const visual = page.locator(".job .visual");
    const snap = async (name: string) => {
      await page.waitForTimeout(230);
      await visual.screenshot({
        path: "artifacts/local-qa/layer-path/" + name + width + ".png",
      });
    };

    const slider = page.getByRole("slider", { name: "层内走线" });
    await expect(slider).toHaveValue("320");
    await slider.press("Home");
    await expect(slider).toHaveValue("0");
    await slider.press("ArrowRight");
    await expect(slider).toHaveValue("1");
    await slider.fill("135");
    await slider.blur();
    const controls = page.locator(".walk button, .walk input");
    expect(
      await controls.evaluateAll(
        (nodes) =>
          new Set(
            nodes.map((n) =>
              Math.round(
                n.getBoundingClientRect().top +
                  n.getBoundingClientRect().height / 2,
              ),
            ),
          ).size,
      ),
    ).toBe(1);
    await page.getByRole("button", { name: "下一段" }).click();
    await expect(slider).toHaveValue("136");
    await page.getByRole("button", { name: "上一段" }).click();
    await expect(slider).toHaveValue("135");
    if (process.env.PATH_CAPTURE) await snap("after");
    await page.getByRole("button", { name: "播放走线" }).click();
    await expect(slider).not.toHaveValue("135");
    await page.getByRole("button", { name: "暂停走线" }).click();
    await expect(page.getByRole("button", { name: "播放走线" })).toBeVisible();
    await page.getByLabel("预览层").press("Home");
    await expect(slider).toHaveValue("1");
    await page.getByLabel("单层").uncheck();
    await expect(slider).toHaveCount(0);
  });
