import { test, expect } from "@playwright/test";
for (const width of [320, 390, 1360]) {
  test("dashboard " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 840 });
    await page.goto("/");
    await expect(page.locator(".device")).toHaveCount(1);
    await expect(page.getByText("68%", { exact: true })).toBeVisible();
    await expect(
      page.locator(
        ".crumb, .live, .printer-card .temps, .printer-card .foot, .swatches",
      ),
    ).toHaveCount(0);
    await expect(page.getByText("查看现场")).toHaveCount(0);
    if (width > 960) await expect(page.locator("main > header")).toHaveCount(0);
    const card = page.locator(".printer-card").first();
    await expect(card.locator(".badge")).toBeVisible();
    const layout = await card.evaluate((el) => {
      const badge = el.querySelector(".badge")!;
      return {
        radius:
          getComputedStyle(el).borderTopLeftRadius ===
          getComputedStyle(badge).borderTopLeftRadius,
        gap:
          badge.getBoundingClientRect().top -
          el.querySelector(".top")!.getBoundingClientRect().top,
      };
    });
    expect(layout.radius).toBe(true);
    expect(Math.abs(layout.gap)).toBeLessThan(1);
    await card.click();
    await expect(page.locator(".temperature-card .temps")).toContainText(
      "218°",
    );
    await expect(page.getByText("此设备不支持余量读取")).toHaveCount(0);
    await expect(page.locator(".tray")).toHaveCount(4);
    await expect(page.locator(".tray em")).toHaveText([
      "上次约 49%",
      "未知",
      "未知",
      "未知",
    ]);
    await page.getByTitle("全屏查看").click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("button", { name: "切换主题" })).toHaveCount(0);
    await expect(page.locator(".printer-head")).not.toContainText("实时更新");
    expect(
      await page.evaluate(() => document.body.scrollWidth),
    ).toBeLessThanOrEqual(width);
    await expect(page.locator(".task-progress")).toContainText("68%");
  });
}
test("overview groups live tasks and faults once and hides empty sections", async ({
  page,
}) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, "EventSource", {
      value: class {
        constructor() {
          Object.assign(window, { overviewStream: this });
        }
      },
    });
  });
  const data = await (await page.request.get("/api/v1/overview")).json();
  const [a, b, photo] = data.devices;
  const spare = { ...photo, id: "spare", name: "备用照片打印机", online: false };
  data.devices.push(spare);
  Object.assign(a, { state: "PREPARE" });
  Object.assign(b, { state: "RUNNING", errors: ["设备告警"] });
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.goto("/");
  const running = page.locator("#overview-running");
  const attention = page.locator("#overview-attention");
  await expect(running.locator(".device")).toHaveCount(1);
  await expect(running).toContainText(a.name);
  await expect(attention.locator(".device")).toHaveCount(2);
  await expect(attention).toContainText(b.name);
  await expect(attention).toContainText(spare.name);
  await expect(page.locator(".device-group")).toHaveCount(2);
  await page.locator('[aria-controls="overview-running"]').click();
  await expect(running).toHaveJSProperty("inert", true);
  await expect(attention).toBeVisible();
  await page.locator('[aria-controls="overview-running"]').click();
  const update = async () => {
    data.timestamp += 1;
    await page.evaluate(
      (snapshot) =>
        (window as any).overviewStream.onmessage({
          data: JSON.stringify(snapshot),
        }),
      data,
    );
  };
  Object.assign(b, { errors: [], state: "FINISH" });
  Object.assign(spare, { online: true });
  Object.assign(a, { state: "IDLE" });
  Object.assign(photo, { state: "RUNNING" });
  await update();
  await expect(attention).toHaveCount(0);
  await expect(running.locator(".device")).toHaveCount(1);
  await expect(running).toContainText(photo.name);
  photo.state = "IDLE";
  await update();
  await expect(page.locator(".device-group,.device")).toHaveCount(0);
  await expect(page.locator(".gantt")).toBeVisible();
  await expect(page.locator(".entry").first()).toBeVisible();
});
test("empty and failed connection", async ({ page }) => {
  await page.route("**/api/v1/events*", (r) => r.abort());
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
  await expect(page.getByRole("heading", { name: "机床状态" })).toHaveCount(0);
  await expect(page.locator("#list-cnc")).toHaveCount(0);
  await expect(page.locator(".camera")).toHaveCount(0);
  await page.goto("/#x2d");
  await expect(page.locator(".camera")).toBeVisible();
  await expect(page.locator(".tray em").first()).toHaveText("上次约 63%");
});
test("loopback device editor", async ({ page }) => {
  await page.goto("http://127.0.0.1:18189/");
  await page.getByRole("button", { name: "添加设备" }).click();
  await page
    .getByRole("combobox", { name: "设备模板" })
    .selectOption("princiao-smart-2-pro");
  await expect(page.locator("input[type=password]")).toHaveCount(0);
  await page.getByLabel("设备名称").fill("临时照片打印机");
  await page.getByLabel("IP 地址").fill("192.168.1.124");
  await page.getByText("测试连接").click();
  await expect(page.locator(".checks")).toContainText(/设备身份\s*通过/);
  await expect(page.locator(".checks")).toContainText(/IPP 状态\s*通过/);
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
    await page.goto("http://127.0.0.1:18188/");
    await page.getByRole("button", { name: "设置", exact: true }).click();
    await expect(
      page.getByRole("region", { name: "网络拓扑图" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "添加设备" }).click();
    await page
      .getByRole("combobox", { name: "设备模板" })
      .selectOption("princiao-smart-2-pro");
    await page.getByLabel("设备名称").fill("Lab photo");
    await page.getByLabel("IP 地址").fill("192.168.1.119");
    await page.getByText("保存配置").click();
    await expect(page.getByText("已保存")).toBeVisible();
    await page.reload();
    const saved = page
      .getByRole("tabpanel", { name: "工作室" })
      .getByRole("button", { name: "Lab photo" });
    await expect(saved).toBeVisible();
    if (width > 740)
      await expect(page.locator("#list-photo")).toContainText("Lab photo");
    await saved.click();
    expect(
      await page.evaluate(() => document.body.scrollWidth),
    ).toBeLessThanOrEqual(width);
    page.once("dialog", (d) => d.accept());
    await page.getByText("移除设备").click();
    await expect(page.getByText("已移除")).toBeVisible();
    await page
      .getByRole("button", {
        name: width < 960 ? "返回总览" : "总览",
        exact: true,
      })
      .click();
    await expect(page.locator(".device")).toHaveCount(1);
  });
}
test("read-only settings expose health without admin controls", async ({
  page,
}) => {
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: false } }),
  );
  await page.goto("/#settings");
  await page.locator(".map-host").click();
  await expect(page.locator(".resources")).toBeVisible();
  await expect(page.getByText("局域网地址")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: "设置" })).toHaveCount(1);
  await expect(page.locator("form")).toHaveCount(0);
  await page.getByRole("radio", { name: "深色" }).check();
  await expect(page.locator(".shell")).toHaveClass(/dark/);
  await expect(page.getByRole("button", { name: "添加设备" })).toHaveCount(0);
});
