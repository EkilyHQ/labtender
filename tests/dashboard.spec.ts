import { test, expect } from "@playwright/test";
for (const width of [320, 390, 1360]) {
  test("dashboard " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 840 });
    await page.goto("/");
    await expect(page.locator(".device")).toHaveCount(4);
    await expect(page.getByText("68%", { exact: true })).toBeVisible();
    await page.locator(".device").first().click();
    await expect(page.getByText("此设备不支持余量读取")).toBeVisible();
    await expect(page.locator(".tray")).toHaveCount(4);
    await expect(page.locator(".tray em")).toHaveCount(0);
    await page.getByTitle("全屏查看").click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "切换主题" }).click();
    await expect(page.locator(".shell")).toHaveClass(/dark/);
    expect(
      await page.evaluate(() => document.body.scrollWidth),
    ).toBeLessThanOrEqual(width);
    const ts = await page.locator(".live").textContent();
    await expect(page.locator(".live")).not.toHaveText(ts!, { timeout: 7000 });
  });
}
test("empty and failed connection", async ({ page }) => {
  await page.route("**/api/v1/events", (r) => r.abort());
  await page.route("**/api/v1/overview", async (r) => {
    const response = await r.fetch();
    await r.fulfill({ json: { ...(await response.json()), devices: [] } });
  });
  await page.goto("/");
  await expect(page.getByText("还没有配置设备")).toBeVisible();
  await page.route("**/api/v1/overview", (r) => r.abort());
  await page.reload();
  await expect(page.getByRole("alert")).toBeVisible();
});
test("capability-specific details", async ({ page }) => {
  await page.goto("/#photo");
  await expect(page.getByText("介质与耗材")).toBeVisible();
  await expect(page.locator(".camera")).toHaveCount(0);
  await page.goto("/#cnc");
  await expect(page.getByText("设备广播")).toBeVisible();
  await expect(page.locator(".camera")).toHaveCount(0);
  await page.goto("/#x2d");
  await expect(page.locator(".camera")).toBeVisible();
  await expect(page.locator(".tray em").first()).toHaveText("余量未知");
});
test("loopback device editor", async ({ page }) => {
  await page.goto("http://127.0.0.1:18185/");
  await page.getByRole("button", { name: "添加设备" }).click();
  await page.locator("select").selectOption("Makera CNC");
  await expect(page.locator("input[type=password]")).toHaveCount(0);
  await page.getByLabel("设备名称").fill("Mill");
  await page.getByLabel("IP 地址").fill("192.168.1.124");
  await page.getByText("测试连接").click();
  await expect(page.getByText("通过", { exact: true })).toBeVisible();
  await page.getByText("保存配置").click();
  await expect(page.getByText("已保存")).toBeVisible();
  await page.getByRole("button", { name: "停用" }).click();
  await expect(page.getByText("已停用")).toBeVisible();
  await page.getByRole("button", { name: "启用" }).click();
  await expect(page.getByText("已启用")).toBeVisible();
  page.once("dialog", (d) => d.accept());
  await page.getByText("移除设备").click();
  await expect(page.getByText("已移除")).toBeVisible();
});

for (const width of [320, 390, 1440]) {
  test("dashboard settings " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/");
    await page.getByRole("button", { name: "设置", exact: true }).click();
    await expect(page.getByRole("heading", { name: "设备列表" })).toBeVisible();
    await page.getByRole("button", { name: "添加设备" }).click();
    await page.locator("select").selectOption("Makera CNC");
    await page.getByLabel("设备名称").fill("Lab mill");
    await page.getByLabel("IP 地址").fill("192.168.1.119");
    await page.getByText("保存配置").click();
    await expect(page.getByText("已保存")).toBeVisible();
    await page.reload();
    await expect(page.getByRole("button", { name: "Lab mill" })).toBeVisible();
    if (width <= 740)
      await page.getByRole("button", { name: "Lab mill" }).click();
    expect(
      await page.evaluate(() => document.body.scrollWidth),
    ).toBeLessThanOrEqual(width);
    page.once("dialog", (d) => d.accept());
    await page.getByText("移除设备").click();
    await expect(page.getByText("已移除")).toBeVisible();
    await page
      .getByRole("button", { name: width < 960 ? "返回总览" : "实验室总览" })
      .click();
    await expect(page.locator(".device")).toHaveCount(4);
  });
}
test("read-only settings expose health without admin controls", async ({
  page,
}) => {
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: false } }),
  );
  await page.goto("/#settings");
  await expect(page.locator(".resources")).toBeVisible();
  await expect(page.getByText("局域网地址")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "设置" })).toHaveCount(1);
  await expect(page.locator("form")).toHaveCount(0);
});
