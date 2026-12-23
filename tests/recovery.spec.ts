import { test, expect, type Page } from "@playwright/test";

const oldIP = "192.168.1.30";
const movedIP = "192.168.1.85";

async function settings(page: Page) {
  const device = {
    id: "unit",
    name: "Printer",
    templateId: "bambu-a1",
    host: oldIP,
    enabled: true,
    online: false,
    address: { mode: "auto" },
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

test("retired bindings, discovery and address offers from an older host stay inert", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 780 });
  const data = await (await page.request.get("/manage/devices")).json();
  const old = {
    driver: "udp-status", model: "Older", name: "旧车间设备", schemaVersion: 2,
    discovery: { method: "udp-status" }, panels: [], options: {},
  };
  data.templates.push({ id: "custom-old", definition: old });
  data.profiles.push({ id: old.driver, kind: "cnc", name: "UDP 广播" });
  data.devices = [
    { id: "unit", templateId: "princiao-smart-2-pro", name: "Photo", host: oldIP, enabled: true },
    ...["makera-cnc","custom-old"].map((templateId,i) => ({
      templateId, name: old.name + i, id: "old"+i, host: movedIP, enabled: true,
      address: { mode: "confirm", suggested: movedIP },
    })),
  ];
  await page.route("**/manage/devices", r => r.fulfill({json:data}));
  const changes: string[] = [];
  page.on("request", r => {
    if (r.method()==="POST" && /\/(save|test|confirm-address)$/.test(r.url())) changes.push(r.url());
  });
  await page.goto("/#settings");
  await expect(page.locator("button.choice").filter({hasText:"Photo"})).toBeVisible();
  await expect(page.locator("body")).not.toContainText(/旧车间设备|确认切换|广播列|换 IP 需确认/);
  await page.getByRole("button",{name:"添加设备",exact:true}).click();
  const templates = page.getByRole("combobox",{name:"设备模板"});
  await expect(templates).toBeVisible();
  await expect(templates).not.toContainText(/旧车间设备|Makera/);
  expect(await page.evaluate(()=>document.body.scrollWidth)).toBe(320);
  expect(changes).toEqual([]);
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
