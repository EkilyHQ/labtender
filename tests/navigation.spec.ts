import { test, expect } from "@playwright/test";

test("settings tabs support arrows and preserve drafts without replaying page motion", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const live = window.EventSource;
    Object.assign(window, {
      framesReceived: 0,
      EventSource: class extends live {
        constructor(url: string, init?: EventSourceInit) {
          super(url, init);
          this.addEventListener(
            "message",
            () => (window as any).framesReceived++,
          );
        }
      },
    });
  });
  await page.goto("/#settings");
  const devices = page.getByRole("tab", { name: "工作室" });
  const appearance = page.getByRole("tab", { name: "看板外观" });
  await page.getByRole("button", { name: "添加设备" }).click();
  await page.getByLabel("设备名称").fill("未保存的设备");
  await page.keyboard.press("Escape");
  await devices.focus();
  await page.keyboard.press("ArrowRight");
  await expect(appearance).toBeFocused();
  await expect(appearance).toHaveAttribute("aria-selected", "true");
  const title = page.getByLabel("看板名称");
  await expect(title).toBeEnabled();
  await title.fill("未保存的外观");
  await appearance.press("Home");
  await page.getByRole("button", { name: "添加设备", exact: true }).click();
  await expect(page.getByLabel("设备名称")).toHaveValue("未保存的设备");
  await page.keyboard.press("Escape");
  await devices.press("End");
  const about = page.getByRole("tab", { name: "关于" });
  await expect(about).toBeFocused();
  await expect(page.getByRole("tabpanel", { name: "关于" })).toBeVisible();
  await about.press("ArrowLeft");
  const agent = page.getByRole("tab", { name: "智能体" });
  await expect(agent).toBeFocused();
  await expect(page.getByRole("tabpanel", { name: "智能体" })).toBeVisible();
  await agent.press("ArrowLeft");
  await expect(appearance).toBeFocused();
  await expect(title).toHaveValue("未保存的外观");
  await expect(page.locator("#panel-1")).toHaveCSS(
    "animation-name",
    "reveal-panel",
  );
  await page.evaluate(() => {
    document
      .querySelector("main .content")!
      .setAttribute("data-test-stable", "true");
  });
  // Real device events must still arrive while the settings draft is open,
  // without rendering heartbeat text or remounting the settings panel.
  const count = () =>
    page.evaluate(() => (window as any).framesReceived as number);
  const before = await count();
  await expect.poll(count, { timeout: 7000 }).toBeGreaterThan(before);
  await expect(page.locator("#list-3d .entry-state").first()).toContainText("打印中");
  await expect(page.locator("#list-cnc")).toHaveCount(0);
  await expect(page.locator("main .content")).toHaveAttribute(
    "data-test-stable",
    "true",
  );
  await expect(title).toHaveValue("未保存的外观");
});

async function mockSettingsDevices(page: import("@playwright/test").Page) {
  await page.route("**/manage/devices", async (route) =>
    route.fulfill({
      json: {
        ...(await (await route.fetch()).json()),
        version: "demo",
        devices: [
          {
            id: "a",
            model: "A1",
            templateId: "bambu-a1",
            name: "A1",
            host: "192.168.1.1",
            online: true,
            enabled: true,
          },
          {
            id: "photo",
            model: "Smart 2 Pro",
            templateId: "princiao-smart-2-pro",
            name: "Lab photo",
            host: "192.168.1.2",
            enabled: true,
          },
        ],
      },
    }),
  );
}

test("mobile device selection and reduced motion", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 320, height: 760 });
  await mockSettingsDevices(page);
  await page.goto("/#settings");
  const photo = page.getByRole("button", { name: /Lab photo/ });
  await photo.click();
  await expect(page.getByLabel("设备名称")).toHaveValue("Lab photo");
  const editor = page.getByRole("region", { name: "设备配置" });
  await expect(editor.getByText("访问码")).toHaveCount(0);
  await expect(editor.locator('input[type="password"]')).toHaveCount(0);
  await expect(page.locator("main .content")).toHaveCSS(
    "animation-name",
    "none",
  );
  await expect(page.locator(".editor form")).toHaveCSS(
    "animation-name",
    "none",
  );
  await page
    .locator("dialog.option-sheet[open] .bar")
    .getByRole("button", { name: "关闭", exact: true })
    .click();
  await expect(photo).toBeFocused();
  await page.getByRole("tab", { name: "看板外观" }).click();
  await expect(page.locator("#panel-1")).toHaveCSS("animation-name", "none");
  expect(await page.evaluate(() => document.body.scrollWidth)).toBe(320);
});

test("type overview scopes devices, summaries and detail navigation", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 820 });
  await page.goto("/");
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  await button("3D 打印机总览").click();
  await expect(page.locator(".device")).toHaveCount(2);
  await expect(page.locator(".summary")).toContainText("2 / 2");
  await expect(page.locator(".summary")).toContainText("工作中");
  await button("收起3D 打印机").press("Enter");
  await expect(button("展开3D 打印机")).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  await expect(page).toHaveURL(/#type\/3d$/);
  await page.reload();
  await expect(button("展开3D 打印机")).toBeVisible();
  await expect(page.locator("#list-3d")).toHaveJSProperty("inert", true);
  await expect(page.locator("#list-photo")).toHaveJSProperty("inert", false);
  await page.locator(".device").first().click();
  await expect(page.locator(".camera")).toBeVisible();
  await button("返回3D 打印机总览").click();
  await expect(page.locator(".device")).toHaveCount(2);
  await button("展开3D 打印机").click();
  await button("照片打印机总览").click();
  await expect(page.locator(".device")).toHaveCount(1);
  await expect(page.locator(".device")).toContainText("色带");
  await expect(button("数控机床总览")).toHaveCount(0);
  await button("返回总览").click();
  await expect(page.locator(".device")).toHaveCount(1);
});

test("mobile type navigation folds independently and dismisses on selection", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 740 });
  await page.goto("/");
  const menu = page.getByLabel("设备导航");
  await menu.click();
  await page.getByLabel("收起照片打印机").click();
  await expect(page.locator("aside")).toBeVisible();
  await page.getByLabel("3D 打印机总览").click();
  await expect(page.locator("aside")).toBeHidden();
  await expect(page.locator(".device")).toHaveCount(2);
  await menu.click();
  await page.keyboard.press("Escape");
  await expect(page.locator("aside")).toBeHidden();
  await expect(page).toHaveURL(/#type\/3d$/);
  expect(await page.evaluate(() => document.body.scrollWidth)).toBe(320);
});

test("empty type and disconnected overview stay scoped", async ({ page }) => {
  await page.route("**/api/v1/events*", (r) => r.abort());
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    data.devices = data.devices.filter(
      (d: { kind: string }) => d.kind !== "3d",
    );
    await r.fulfill({ json: data });
  });
  await page.goto("/#type/3d");
  await expect(page.getByText("该类型暂无设备")).toBeVisible();
  await expect(page.locator(".device")).toHaveCount(0);
  await page.route("**/api/v1/overview", (r) => r.abort());
  await page.reload();
  await expect(page.getByRole("alert")).toBeVisible();
});

test("sidebar separates navigation and scrolls devices independently", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1040, height: 604 });
  const start = await page.evaluate(
    () => new Date(2026, 11, 12, 23, 30).getTime() / 1000,
  );
  await page.route("**/api/v1/events*", (route) => route.abort());
  await page.route("**/api/v1/overview", async (route) => {
    const data = await (await route.fetch()).json();
    // Settings tests can temporarily register another device on this demo server.
    data.devices = data.devices.filter((d: { id: string }) =>
      ["a1", "x2d", "photo"].includes(d.id),
    );
    const first = data.devices[0];
    data.timestamp = start;
    Object.assign(first, {
      minutes: 75,
      name: "Bambu Lab A1 · 工作室三号机 · 窗边",
    });
    for (let i = 0; i < 8; i++)
      data.devices.push({ ...first, id: "demo-" + i });
    data.devices.push({ ...first, id: "spare" });
    Object.assign(data.devices.at(-1), {
      online: false,
      connection: "offline",
      updated: null,
    });
    await route.fulfill({ json: data });
  });
  await page.goto("/#a1");
  const side = page.locator("aside");
  const list = side.locator(".device-nav");
  const selected = side.locator('[aria-current="page"]');
  const settings = side.getByRole("button", { name: "设置", exact: true });
  await expect(selected).toHaveCount(1);
  await expect(side.locator(".device-heading")).toContainText("11 / 12 在线");
  await expect(selected.locator(".entry-state")).toContainText("打印中 68%");
  await expect(selected.locator(".entry-hint")).toHaveText("剩 1 小时 15 分");
  await expect(selected.locator(".entry-hint")).toHaveAttribute("title", "12/13 00:45 完成");
  await expect(side.locator(".entry.offline")).toContainText("暂无记录");
  await expect(
    side.locator(".entry.offline .signal, .entry.offline .track"),
  ).toHaveCount(0);
  const title = selected.locator(".entry-name span").first();
  expect(await title.evaluate((el) => el.clientWidth >= el.scrollWidth)).toBe(
    true,
  );
  const top = await settings.boundingBox();
  await list.evaluate((el) => (el.scrollTop = el.scrollHeight));
  await expect(side.locator(".entry.offline")).toBeInViewport();
  await expect(selected).not.toBeInViewport();
  await expect(side.getByText("总览", { exact: true })).toBeInViewport();
  expect(await settings.boundingBox()).toEqual(top);
  expect(await list.evaluate((el) => el.scrollWidth)).toEqual(
    await list.evaluate((el) => el.clientWidth),
  );
  await settings.click();
  await expect(settings).toHaveAttribute("aria-current", "page");
  await expect(selected).toHaveCount(1);
});

test("mobile sidebar can close in place and keeps its selected group discoverable", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 660 });
  await page.goto("/#x2d");
  const side = page.locator("aside");
  const menu = page.getByLabel("设备导航", { exact: true });
  await menu.click();
  const current = side.locator('.entry[aria-current="page"]');
  await expect(current).toContainText("Bambu Lab X2D");
  await side.getByLabel("收起3D 打印机").click();
  await expect(side.locator(".contains-current")).toContainText("3D 打印机");
  await side.getByRole("button", { name: "关闭菜单" }).click();
  await expect(side).toBeHidden();
  await expect(page).toHaveURL(/#x2d$/);
  await menu.click();
  await side.getByLabel("展开3D 打印机").press("Enter");
  await expect(current).toBeInViewport();
  await side.getByRole("button", { name: "设置", exact: true }).click();
  await expect(side).toBeHidden();
  await expect(page).toHaveURL(/#settings$/);
});

test("map and library selection retain focus, stable icons and rounded corners", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1237, height: 777 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await mockSettingsDevices(page);
  await page.goto("/#settings");
  const second = page.locator(".map-leaf").nth(1);
  const icon = second.locator(".unit");
  await expect(icon).toBeVisible();
  const box = await icon.boundingBox();
  await second.hover();
  expect(await icon.boundingBox()).toEqual(box);
  await second.click();
  await expect(page.getByRole("dialog", { name: "Lab photo" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(second).toBeFocused();
  expect(await icon.boundingBox()).toEqual(box);
  await second.press("Enter");
  await page.getByRole("button", { name: "管理模板" }).click();
  const active = page.locator('.item[aria-pressed="true"]:visible').first();
  await expect(active).toBeVisible();
  expect(
    await active.evaluate((el) => {
      const bar = getComputedStyle(el, "::before");
      const radius = parseFloat(getComputedStyle(el).borderTopLeftRadius);
      return (
        bar.content !== "none" &&
        parseFloat(bar.top) >= radius &&
        parseFloat(bar.bottom) >= radius &&
        parseFloat(bar.height) > 0
      );
    }),
  ).toBe(true);
});
