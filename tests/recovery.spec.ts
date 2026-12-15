import { test, expect, type Page } from "@playwright/test";

const oldIP = "192.168.1.30";
const movedIP = "192.168.1.85";

async function settings(page: Page, cnc = false) {
  const device = {
    id: "unit",
    name: cnc ? "Mill" : "Printer",
    templateId: cnc ? "makera-cnc" : "bambu-a1",
    host: oldIP,
    enabled: true,
    online: false,
    address: cnc ? { mode: "confirm", suggested: movedIP } : { mode: "auto" },
  };
  const data = { devices: [device], version: "start", editVersion: "original" };
  // Keep the real template catalog, but serve simulated changes from this test.
  // Polling every five seconds can race the demo server's idle connection timeout.
  const response = await page.request.get("/manage/devices");
  expect(response.ok()).toBeTruthy();
  const initial = await response.json();
  await page.route("**/manage/devices", (route) =>
    route.fulfill({ json: { ...initial, ...data } }),
  );
  await page.goto("/#settings");
  await page.locator("button.choice").filter({ hasText: device.name }).click();
  await expect(page.getByLabel("IP 地址")).toHaveValue(oldIP);
  return {
    move() {
      data.version = "moved";
      Object.assign(device, {
        online: true,
        host: movedIP,
        address: { mode: device.address.mode, previous: oldIP },
      });
    },
    edit() {
      data.version = data.editVersion = "edited";
    },
    device,
  };
}

test("automatic IP updates preserve unsaved edits and invalidate stale saves", async ({
  page,
}) => {
  const changes = await settings(page);
  await expect(page.getByText("自动跟随 IP")).toBeVisible();
  const name = page.getByLabel("设备名称");
  await name.fill("我的草稿");
  await page.getByLabel("访问码").fill("abcdefgh");
  changes.move();
  await expect(page.getByLabel("IP 地址")).toHaveValue(movedIP, {
    timeout: 8000,
  });
  await expect(page.locator(".last-address")).toContainText(oldIP);
  await expect(name).toHaveValue("我的草稿");
  await expect(page.getByLabel("访问码")).toHaveValue("abcdefgh");
  await expect(page.getByRole("alert")).toHaveCount(0);
  await page.route("**/manage/test", async (route) => {
    expect(route.request().postDataJSON()).toMatchObject({
      version: "moved",
      host: movedIP,
      name: "我的草稿",
    });
    await route.fulfill({ json: { telemetry: true } });
  });
  await page.getByRole("button", { name: "测试连接" }).click();
  await expect(page.locator(".checks")).toContainText("通过");
  changes.edit();
  await expect(page.getByRole("alert")).toContainText("其他窗口", {
    timeout: 8000,
  });
  await expect(name).toHaveValue("我的草稿");
});

test("a CNC address change needs explicit confirmation, unrelated edits stay local", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 780 });
  const changes = await settings(page, true);
  const name = page.getByLabel("设备名称");
  await name.fill("未保存");
  const confirm = page.getByRole("button", { name: "确认切换" });
  await expect(confirm).toBeVisible();
  await expect(page.locator(".address-offer")).toContainText(movedIP);
  expect(await page.evaluate(() => document.body.scrollWidth)).toBe(320);
  let calls = 0;
  await page.route("**/manage/confirm-address", async (route) => {
    calls++;
    const request = route.request();
    expect(request.headers()["x-labtender"]).toBe("manage");
    expect(request.postDataJSON()).toEqual({
      id: "unit",
      host: movedIP,
      version: "start",
    });
    changes.move();
    await route.fulfill({ json: { ok: true, id: "unit" } });
  });
  await confirm.click();
  await expect(page.getByLabel("IP 地址")).toHaveValue(movedIP);
  await expect(confirm).toHaveCount(0);
  await expect(name).toHaveValue("未保存");
  await expect(page.locator(".feedback")).toHaveText("设备地址已更新");
  expect(calls).toBe(1);
});

test("a withdrawn offer cannot switch the CNC", async ({ page }) => {
  const { device } = await settings(page, true);
  await page.route("**/manage/confirm-address", async (route) => {
    Object.assign(device, { address: { mode: "confirm", status: "conflict" } });
    await route.fulfill({
      status: 409,
      json: { detail: "新地址已失效或有冲突，请等待最新广播" },
    });
  });
  await page.getByRole("button", { name: "确认切换" }).click();
  await expect(page.getByRole("alert")).toContainText("已失效");
  await expect(page.locator(".address-note")).toContainText("地址冲突", {
    timeout: 8000,
  });
  await expect(page.getByRole("button", { name: "确认切换" })).toHaveCount(0);
  await expect(page.getByLabel("IP 地址")).toHaveValue(oldIP);
});

test("private node panel presents the configured LAN bookmark, including custom port", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 780 });
  const url = "http://lab-node.local:8180/";
  await page.route("**/manage/nodes", async (route) => {
    const [node] = await (await route.fetch()).json();
    node.network.dashboardUrl = url;
    await route.fulfill({ json: [node] });
  });
  await page.goto("/#settings");
  await page.locator(".map-host").click();
  const link = page.getByRole("link", { name: "lab-node.local:8180" });
  await expect(link).toHaveAttribute("href", url);
  await expect(link).toHaveAttribute("rel", "noopener noreferrer");
  expect(await page.evaluate(() => document.body.scrollWidth)).toBe(320);
});
