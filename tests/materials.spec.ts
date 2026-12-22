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
                  r.width >= Math.min(200, box.width - 8) &&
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
      const rolls = page.locator(".supply:not(.ribbon)");
      await expect(rolls).toHaveCount(9);
      expect(
        await rolls
          .locator(".tile-heading b")
          .evaluateAll((els) =>
            els.every((el) => el.scrollWidth <= el.clientWidth),
          ),
      ).toBe(true);
      const refresh = page.getByRole("button", { name: "刷新耗材" });
      const size = await refresh.boundingBox();
      expect(size).not.toBeNull();
      expect(size!.width).toBe(size!.height);
      await expectFullRows(page);
      await expect(page.locator("main")).toContainText("线材 9 条 · 色带 1 台");
      await expect(page.locator(".supply.ribbon")).toContainText("80%");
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
      await expect(rolls.filter({ hasText: "#FEAA43" }).first()).toBeHidden();
      await page
        .locator(".toggle-group")
        .filter({ hasText: "PLA Basic" })
        .click();
      await expectFullRows(page);
      const moved = rolls.filter({ hasText: "49%" });
      await expect(moved.locator(".tile-heading b")).toHaveText("#FEAA43");
      await expect(moved.locator(".position")).toHaveText("49%");
      await expect(moved).not.toContainText(/AMS|A1|X2D/);
      await expect(rolls.filter({ hasText: "颜色未知" })).toHaveCount(1);
      await expect(moved).not.toContainText("来自 Bambu Lab X2D");
      await moved.click();
      const dialog = page.getByRole("dialog");
      await expect(dialog).toContainText("来自 Bambu Lab X2D");
      await expect(dialog).toContainText("上次估算");
      await expect(dialog).toContainText("首次识别");
      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
      await expect(moved).toBeFocused();
      await page.locator(".supply.ribbon").click();
      await expect(dialog).toContainText("设备上报");
      await dialog.getByRole("button", { name: "关闭耗材详情" }).click();
      await expect(dialog).toBeHidden();
      await expect(rolls.filter({ hasText: "100%" })).toHaveCount(0);
      expect(await page.evaluate(() => document.body.scrollWidth)).toBe(width);
      const filters = page.locator(".filters button");
      await expect(filters).toHaveText(["全部", "3D 打印机", "照片打印机"]);
      await page.getByLabel("耗材类型").selectOption("PLA");
      await filters.nth(2).click();
      await expect(page.getByLabel("耗材类型")).toHaveValue("");
      await expect(page.locator(".supply")).toHaveCount(1);
      await expect(page.locator(".supply b")).toHaveText(
        "Princiao Smart 2 Pro",
      );
      await expect(page.locator(".supply .position")).toHaveText("80%");
      await expect(page.locator(".supply")).not.toContainText("设备上报");
      await expectFullRows(page);
      await page.getByLabel("耗材类型").selectOption("色带");
      await filters.nth(1).click();
      await expect(page.locator(".supply")).toHaveCount(9);
      await expect(rolls).toHaveCount(9);
      await expect(rolls.filter({ hasText: "历史" })).toHaveCount(0);
      await page.getByLabel("耗材类型").selectOption("PETG");
      await rolls.click();
      await expect(dialog).toContainText("历史记录");
      await page.keyboard.press("Escape");
      await page.getByLabel("耗材类型").selectOption("");
      await filters.first().click();
      await expect(page.locator(".supply")).toHaveCount(10);
      await expect(
        rolls.locator(".quantity").filter({ hasText: /^0%$/ }),
      ).toHaveCount(1);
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
  await expect(page.getByRole("alert")).toContainText("无法读取耗材记录");
});
test("tile age follows the last reading or identification and advances", async ({
  page,
}) => {
  const now = 1800000000;
  await page.clock.install({ time: new Date(now * 1000) });
  await page.route("**/api/v1/materials", async (route) => {
    const data = await (await route.fetch()).json();
    data.items = [0, 302, 7400, null].map((delay, i) => ({
      ...data.items[0],
      id: String(i),
      remaining: delay === null ? null : 72,
      remainingAt: delay === null ? null : now - delay,
      lastSeen: delay === null ? now - 86400 : now,
    }));
    await route.fulfill({ json: data });
  });
  await page.goto("/#materials");
  const times = page.locator(".supply:not(.ribbon) .age");
  await expect(times).toHaveCount(4);
  for (const text of ["刚刚", "5 分钟前", "2 小时前", "1 天前"])
    await expect(times.filter({ hasText: text })).toHaveCount(1);
  const refreshed = page.waitForResponse("**/api/v1/materials");
  await page.clock.fastForward(61000);
  await refreshed;
  await expect(times.filter({ hasText: "1 分钟前" })).toHaveCount(1);
});
test("groups animate in both directions and respect reduced motion", async ({
  page,
}) => {
  await page.goto("/#materials");
  const toggle = page.locator(".toggle-group").filter({ hasText: "PLA Basic" });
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

test("show catalog names and search by official number", async ({ page }) => {
  const samples = [
    ["GFA00", "FFFFFF", "玉石白"],
    ["GFA00", "3F8E43", "圣诞绿"],
    ["GFA00", "00AE42", "拓竹绿"],
    ["GFA00", "FF9016", "南瓜橙"],
    ["GFA00", "00B1B7", "松石绿"],
    ["GFA00", "8E9089", "灰色"],
    ["GFA00", "000000", "黑色"],
    ["GFA17", "F5DBAB", "黄水晶"],
    ["GFA01", "FFFFFF", "象牙白"],
    ["GFA00", "FF9017", "#FF9017"],
    ["", "FFFFFF", "#FFFFFF"],
  ];
  await page.route("**/api/v1/materials", async (route) => {
    const data = await (await route.fetch()).json();
    data.items = samples.map(([profile, color], i) => ({
      ...data.items[0],
      id: String(i),
      remaining: [0, 7, 72, 100][i] ?? null,
      remainingAt: 12345,
      profile,
      color,
      colorName: samples[i][2].startsWith("#") ? undefined : samples[i][2],
      colorNumber: profile === "GFA17" ? "13410" : undefined,
      name:
        profile === "GFA17"
          ? "PLA Translucent"
          : profile === "GFA01"
            ? "PLA Matte"
            : "PLA Basic",
    }));
    await route.fulfill({ json: data });
  });
  await page.goto("/#materials");
  const labels = page.locator(".supply:not(.ribbon) .tile-heading b");
  await expect(labels).toHaveCount(samples.length);
  await expect(page.locator(".supply:not(.ribbon) .position")).toHaveText(
    samples.map(() => /^(余量未知|\d+%)$/),
  );
  const bars = page.locator(".supply:not(.ribbon) .level");
  await expect(bars).toHaveCount(4);
  const widths = await bars.evaluateAll((nodes) =>
    nodes.map((node) => node.getBoundingClientRect().width),
  );
  expect(Math.min(...widths)).toBeGreaterThan(0);
  expect(Math.max(...widths) - Math.min(...widths)).toBeLessThan(1);
  for (const value of [0, 7, 72, 100]) {
    const row = page
      .locator(".position")
      .filter({ hasText: new RegExp("^" + value + "%$") });
    await expect(row.locator(".level > span")).toHaveAttribute(
      "style",
      "width: " + value + "%;",
    );
  }
  expect((await labels.allTextContents()).sort()).toEqual(
    samples.map((s) => s[2]).sort(),
  );
  await page.getByLabel("搜索耗材").fill("黄水晶");
  await expect(page.locator(".supply")).toHaveCount(1);
  await page.getByLabel("搜索耗材").fill("13410");
  await page.locator(".supply").click();
  await expect(page.getByRole("dialog")).toContainText("13410");
  await expect(page.getByRole("dialog")).toContainText("黄水晶 · #F5DBAB");
});

test("ribbon follows the device name after refresh", async ({ page }) => {
  let device = "照片机一号";
  await page.route("**/api/v1/materials", async (route) => {
    const data = await (await route.fetch()).json();
    data.ribbons[0].device = device;
    await route.fulfill({ json: data });
  });
  await page.goto("/#materials");
  const title = page.locator(".supply.ribbon b");
  await expect(title).toHaveText(device);
  device = "工作室照片打印机 Princiao Smart 2 Pro";
  await page.getByRole("button", { name: "刷新耗材" }).click();
  await expect(title).toHaveText(device);
  await page.getByLabel("搜索耗材").fill(device);
  await expect(title).toBeVisible();
  await expect(title).toHaveAttribute("title", device);
  await expect(title).toHaveCSS("white-space", "nowrap");
  await expect(title).toHaveCSS("text-overflow", "ellipsis");
  expect(await title.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(
    true,
  );
  await expect(page.locator(".ribbon .tile-heading")).toHaveCSS(
    "flex-wrap",
    "nowrap",
  );
});
