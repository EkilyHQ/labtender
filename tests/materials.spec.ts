import { test, expect } from "@playwright/test";
// Text assertions alone pass even if an overflow-hidden panel clips every row.
async function expectFullRows(page: import("@playwright/test").Page) {
  await expect
    .poll(() =>
      page.locator(".toggle-group").evaluateAll(
        (buttons) =>
          buttons.length > 0 &&
          buttons.every((button) => {
            const panel = button.nextElementSibling!;
            const box = panel.getBoundingClientRect();
            return (
              box.width >= button.clientWidth - 1 &&
              [...panel.querySelectorAll(".supply")].every((row) => {
                const r = row.getBoundingClientRect();
                return (
                  r.height > 0 &&
                  r.width >= box.width - 1 &&
                  r.top >= box.top - 1 &&
                  r.bottom <= box.bottom + 1 &&
                  r.left >= box.left - 1 &&
                  r.right <= box.right + 1
                );
              })
            );
          }),
      ),
    )
    .toBe(true);
}

for (const width of [320, 1440]) {
  test(
    "material history and independent estimates " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 850 });
      await page.goto("/");
      await page.getByRole("button", { name: "耗材库", exact: true }).click();
      const rolls = page.locator(".supply").filter({ hasNotText: "色带" });
      await expect(rolls).toHaveCount(9);
      const refresh = page.getByRole("button", { name: "刷新耗材" });
      const size = await refresh.boundingBox();
      expect(size).not.toBeNull();
      expect(size!.width).toBe(size!.height);
      await expectFullRows(page);
      await expect(page.locator("main")).toContainText("线材 9 条 · 色带 1 台");
      await expect(
        page.locator(".supply").filter({ hasText: "色带" }),
      ).toContainText("80%");
      await page.getByLabel("耗材类型").selectOption("色带");
      await expect(page.locator(".supply")).toHaveCount(1);
      await page.getByLabel("耗材类型").selectOption("PETG");
      await expect(rolls).toHaveCount(1);
      await page.getByLabel("耗材类型").selectOption("");
      await expect(page.locator(".toggle-group")).toHaveCount(4);
      await page
        .locator(".toggle-group")
        .filter({ hasText: "PLA Basic" })
        .click();
      await expect(rolls.filter({ hasText: "PLA Basic" }).first()).toBeHidden();
      await page
        .locator(".toggle-group")
        .filter({ hasText: "PLA Basic" })
        .click();
      await expectFullRows(page);
      const moved = rolls.filter({ hasText: "约 49%" });
      await expect(moved).toContainText("Bambu Lab A1");
      await expect(moved).toContainText("来自 Bambu Lab X2D");
      await expect(moved).toContainText("上次估算");
      await expect(rolls.filter({ hasText: "100%" })).toHaveCount(0);
      expect(await page.evaluate(() => document.body.scrollWidth)).toBe(width);
      const filters = page.locator(".filters button");
      await expect(filters).toHaveText(["全部", "3D 打印机", "照片打印机"]);
      await page.getByLabel("耗材类型").selectOption("PLA");
      await filters.nth(2).click();
      await expect(page.getByLabel("耗材类型")).toHaveValue("");
      await expect(page.locator(".supply")).toHaveCount(1);
      await expect(page.locator(".supply")).toContainText("色带");
      await expectFullRows(page);
      await page.getByLabel("耗材类型").selectOption("色带");
      await filters.nth(1).click();
      await expect(page.locator(".supply")).toHaveCount(9);
      await expect(rolls).toHaveCount(9);
      await expect(rolls.filter({ hasText: "历史" })).toHaveCount(1);
      await filters.first().click();
      await expect(page.locator(".supply")).toHaveCount(10);
      await expect(rolls.filter({ hasText: "约 0%" })).toHaveCount(1);
      await page.getByLabel("搜索耗材").fill("#FEAA43");
      await expect(rolls).toHaveCount(1);
      await page.getByLabel("搜索耗材").fill("no match");
      await expect(page.getByText("没有符合条件的耗材")).toBeVisible();
    },
  );
}
test("materials remain accessible to read-only viewers", async ({ page }) => {
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: false } }),
  );
  await page.route("**/api/v1/materials", (r) =>
    r.fulfill({ json: { items: [] } }),
  );
  await page.goto("/#materials");
  await expect(page.getByText("尚未识别到耗材")).toBeVisible();
  await page.route("**/api/v1/materials", (r) => r.fulfill({ status: 503 }));
  await page.getByLabel("刷新耗材").click();
  await expect(page.getByRole("alert")).toContainText("无法更新");
});
test("groups animate in both directions and respect reduced motion", async ({
  page,
}) => {
  await page.goto("/#materials");
  const toggle = page.getByRole("button", { name: /PLA Basic/ });
  await toggle.waitFor();
  for (const expanded of [false, true]) {
    const middle = await toggle.evaluate(async (el) => {
      const panel = el.nextElementSibling!;
      const full = panel.firstElementChild!.scrollHeight;
      (el as HTMLButtonElement).click();
      await Promise.resolve();
      const animation = panel
        .getAnimations()
        .find(
          (a) =>
            (a as CSSTransition).transitionProperty === "grid-template-rows",
        )!;
      animation.pause();
      animation.currentTime = 120;
      const fraction = panel.getBoundingClientRect().height / full;
      animation.finish();
      return fraction;
    });
    expect(middle).toBeGreaterThan(0);
    expect(middle).toBeLessThan(1);
    await expect(toggle).toHaveAttribute("aria-expanded", String(expanded));
    await toggle.evaluate((el) =>
      Promise.all(
        el.nextElementSibling!.getAnimations().map((a) => a.finished),
      ).then(() => undefined),
    );
  }
  expect(
    await toggle.evaluate((el) => el.nextElementSibling!.clientHeight),
  ).toBeGreaterThan(0);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await toggle.press("Space");
  expect(
    await toggle.evaluate(
      (el) => el.nextElementSibling!.getAnimations().length,
    ),
  ).toBe(0);
  expect(
    await toggle.evaluate((el) => el.nextElementSibling!.clientHeight),
  ).toBe(0);
  await page.getByLabel("刷新耗材").click();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
});
