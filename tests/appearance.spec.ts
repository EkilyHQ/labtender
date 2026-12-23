import { test, expect } from "@playwright/test";
test("local logo and text sync across views and can be restored", async ({
  page,
  browser,
}) => {
  const mobile = await browser.newPage({
    viewport: { width: 390, height: 844 },
  });
  await mobile.goto("http://127.0.0.1:18184/");
  await page.setViewportSize({ width: 1360, height: 768 });
  await page.goto("/");
  await expect(page.locator(".sidebar-status")).toHaveCount(0);
  await expect(page.locator("main .pi-status")).toHaveCount(0);
  await expect(mobile.locator(".pi-status:visible")).toHaveCount(0);
  await page.getByRole("button", { name: "设置", exact: true }).click();
  await page.getByRole("tab", { name: "看板外观" }).click();
  const file = page
    .getByRole("tabpanel", { name: "看板外观" })
    .locator("input[type=file]");
  await file.setInputFiles({
    name: "bad.png",
    mimeType: "image/png",
    buffer: Buffer.from("bad"),
  });
  await expect(page.getByText("图片无法读取，请换一张图片")).toBeVisible();
  await file.setInputFiles("public/mark.svg");
  await page.getByLabel("看板名称").fill("测试实验室");
  await page.getByRole("button", { name: "保存外观" }).click();
  await expect(page.locator(".brand span")).toHaveText("测试实验室");
  await expect(mobile.locator(".mobile span")).toHaveText("测试实验室", {
    timeout: 7000,
  });
  await expect(page).toHaveTitle("测试实验室 · 设置");
  await expect(mobile).toHaveTitle("测试实验室 · 总览");
  await page.reload();
  await page.getByRole("tab", { name: "看板外观" }).click();
  await expect(page.locator(".brand img")).toHaveAttribute(
    "src",
    /^data:image\/png/,
  );
  await expect
    .poll(() =>
      page
        .locator(".brand img")
        .evaluate((img: HTMLImageElement) => img.naturalWidth),
    )
    .toBe(128);
  await page.getByRole("button", { name: "恢复默认" }).click();
  await page.getByRole("button", { name: "保存外观" }).click();
  await expect(mobile.locator(".mobile span")).toHaveText("Labtender", {
    timeout: 7000,
  });
  await expect(page.locator(".brand img")).toHaveAttribute("src", "/mark.svg");
  await mobile.close();
});

for (const width of [320, 1268]) {
  test(
    "browser theme follows system or stays fixed at " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 850 });
      await page.emulateMedia({ colorScheme: "light" });
      await page.goto("/#settings");
      const appearance = page.getByRole("tab", { name: "看板外观" });
      await appearance.click();
      const radio = (name: string) => page.getByRole("radio", { name });
      const shell = page.locator(".shell");
      await expect(radio("跟随系统")).toBeChecked();
      await expect(shell).not.toHaveClass(/dark/);
      await page.emulateMedia({ colorScheme: "dark" });
      await expect(shell).toHaveClass(/dark/);
      await radio("浅色").check();
      await expect(shell).not.toHaveClass(/dark/);
      await page.reload();
      await appearance.click();
      await expect(radio("浅色")).toBeChecked();
      await expect(shell).not.toHaveClass(/dark/);
      await radio("深色").check();
      await page.emulateMedia({ colorScheme: "light" });
      await expect(shell).toHaveClass(/dark/);
      await page.goto("/#a1");
      await expect(page.locator(".camera")).toBeVisible();
      await expect(shell).toHaveClass(/dark/);
      await page.goto("/#settings");
      await appearance.click();
      await radio("深色").press("ArrowLeft");
      await expect(radio("跟随系统")).toBeChecked();
      await expect(shell).not.toHaveClass(/dark/);
      expect(await page.evaluate(() => document.body.scrollWidth)).toBe(width);
    },
  );
}
test("theme applies across tabs and tolerates blocked browser storage", async ({
  page,
  context,
}) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/");
  const other = await context.newPage();
  await other.goto("http://127.0.0.1:18184/#settings");
  await other.getByRole("tab", { name: "看板外观" }).click();
  await other.getByRole("radio", { name: "深色" }).check();
  await expect(page.locator(".shell")).toHaveClass(/dark/);
  await other.close();
  await page.addInitScript(() =>
    Object.defineProperty(window, "localStorage", {
      get() {
        throw new Error("storage is blocked");
      },
    }),
  );
  await page.goto("/#settings");
  await page.reload();
  await page.getByRole("tab", { name: "看板外观" }).click();
  await expect(page.getByRole("radio", { name: "跟随系统" })).toBeChecked();
  await page.getByRole("radio", { name: "深色" }).check();
  await expect(page.locator(".shell")).toHaveClass(/dark/);
});

test("mobile settings and appearance tab fit at the start of both transitions", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 850 });
  await page.goto("/");
  await page.addStyleTag({
    content:
      'main > .content, [role="tabpanel"] { animation-play-state: paused !important; }',
  });
  await page.getByRole("button", { name: "设置", exact: true }).click();
  await page.getByRole("tab", { name: "看板外观" }).click();
  await expect(page.getByRole("radiogroup")).toBeVisible();
  for (const panel of ["main > .content", "#panel-1"]) {
    await expect(page.locator(panel)).toHaveCSS(
      "animation-play-state",
      "paused",
    );
  }
  expect(await page.evaluate(() => document.body.scrollWidth)).toBe(320);
});

for (const scheme of ["light", "dark"] as const) {
  test(
    "device states stay legible and distinct in " + scheme,
    async ({ page }) => {
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await page.setViewportSize({ width: 1280, height: 850 });
      await page.route("**/api/v1/events*", (r) => r.abort());
      await page.route("**/api/v1/overview", async (r) => {
        const data = await (await r.fetch()).json();
        // Settings tests may add a temporary device to the same demo server.
        data.devices = ["a1", "x2d", "photo"].map((id) =>
          data.devices.find((d: { id: string }) => d.id === id),
        );
        const [a1, second, photo] = data.devices;
        Object.assign(second, {
          state: "PAUSE",
          pauseReason: "manual",
          errors: [],
        });
        data.devices.push({ ...photo, id: "spare", name: "备用照片打印机", online: false });
        data.devices.push({
          ...a1,
          id: "fault",
          state: "FAILED",
          errors: ["示例故障"],
        });
        await r.fulfill({ json: data });
      });
      await page.goto("/");
      const badges = page.locator(".device .badge");
      await expect(badges).toHaveText([
        "打印中",
        "手动暂停",
        "离线",
        "打印失败",
      ]);
      const styles = await badges.evaluateAll((nodes) => {
        function luminance(rgb: string) {
          const [r, g, b] = rgb
            .match(/\d+/g)!
            .map((x) => Number(x) / 255)
            .map((x) =>
              x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4,
            );
          return r * 0.2126 + g * 0.7152 + b * 0.0722;
        }
        return nodes.map((node) => {
          const { color, backgroundColor } = getComputedStyle(node);
          const fg = luminance(color),
            bg = luminance(backgroundColor);
          return {
            color,
            contrast: (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05),
          };
        });
      });
      expect(new Set(styles.map((s) => s.color)).size).toBe(styles.length);
      for (const s of styles) expect(s.contrast).toBeGreaterThanOrEqual(4.5);
      await page.locator(".printer-card").nth(1).click();
      await expect(page.locator(".printer-head .badge")).toHaveCSS(
        "color",
        styles[1].color,
      );
    },
  );
}

test("browser title tracks the displayed brand and page", async ({ page }) => {
  await page.route("**/api/v1/branding", (r) =>
    r.fulfill({ json: { name: "测试看板", revision: "demo", logo: null } }),
  );
  await page.goto("/");
  for (const [path, title] of [
    ["", "总览"],
    ["materials", "耗材库"],
    ["type/3d", "3D 打印机总览"],
    ["a1", "Bambu Lab A1"],
    ["settings", "设置"],
  ]) {
    await page.evaluate((hash) => {
      location.hash = hash;
    }, path);
    await expect(page).toHaveTitle("测试看板 · " + title);
  }
});
