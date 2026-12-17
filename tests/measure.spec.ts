import { test, expect } from "@playwright/test";
import { fixture, center, node } from "./computeFixture";
for (const width of [1360, 390])
  test("测量各主机 " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 950 });
    const model = center();
    for (const h of model.hosts)
      if (h.summary)
        Object.assign(h.summary, {
          measuring: false,
          measuredAt: h.node === node ? 0 : 1797537600,
          measureBlock: h.summary.current ? "正在处理计算任务" : "",
        });
    Object.assign(model.hosts[0], { node, name: "Mac" });
    Object.assign(model.hosts[1], {
      node: "a".repeat(32),
      name: "树莓派 3",
      summary: {
        ...model.hosts[1].summary,
        current: null,
        scores: null,
        measuredAt: 0,
        measureBlock: "",
      },
    });
    await fixture(page, model);
    await page.goto("/#settings");
    await page
      .locator(".topology")
      .getByRole("button", { name: "计算中心" })
      .click();
    const root = page.locator(".topology .center");
    await expect(root).toContainText("树莓派 3");
    if (process.env.MEASURE_SHOT)
      await root.screenshot({
        path:
          "artifacts/local-qa/cache13/" +
          process.env.MEASURE_SHOT +
          width +
          ".png",
      });
    if (process.env.MEASURE_SHOT === "before") return;
    const button = root.getByRole("button", { name: "树莓派 3 立即测量" });
    let count = 0;
    await page.route("**/manage/compute/measure", async (r) => {
      expect(r.request().postDataJSON()).toEqual({ node: "a".repeat(32) });
      count++;
      await new Promise((res) => setTimeout(res, 180));
      Object.assign(model.hosts[1].summary!, {
        measuredAt: 1797537650,
        scores: { single: 78, multi: 99, ai: 54 },
      });
      await r.fulfill({ json: { ok: true } });
    });
    await button.click();
    await expect(button).toBeDisabled();
    await expect(root).toContainText("单核 78");
    expect(count).toBe(1);
    await expect(
      root.getByRole("button", { name: "Mac 立即测量" }),
    ).toBeEnabled();
    await expect(
      root.getByRole("button", { name: "工作站 立即测量" }),
    ).toBeEnabled();
  });
