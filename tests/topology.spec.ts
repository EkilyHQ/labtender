import { test, expect, type Page } from "@playwright/test";

// A periodic overview refresh can outlive the last topology assertion.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const remoteId = "e".repeat(32);
const scoped = "@" + remoteId + ":a1";
async function setup(page: Page, mixed = false) {
  const peer = {
    name: "西区工作站", transport:"tailscale",
    node: remoteId,
    connected: true,
    online: true,
    requesting: true,
    changed: false,
    devices: [
      {
        id: "a1",
        name: "打印机 A1",
        kind: "3d",
        openFrame: true,
        online: true,
      },
    ],
  };
  const state = { enabled: true, ready: true, mismatch: false, peers: [peer] };
  const requests: string[] = [];
  const locals = [
    {
      id: "a1",
      name: "打印机 A1",
      online: true,
      host: "192.0.2.11",
      templateId: "bambu-a1",
      enabled: true,
    },
    {
      id: "photo",
      name: "工位 02",
      online: false,
      host: "192.0.2.12",
      templateId: "princiao-smart-2-pro",
      enabled: false,
    },
  ];
  await page.addInitScript(() =>
    Object.assign(window, { EventSource: class {} }),
  );
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    const first = data.devices.find((d: { id: string }) => d.id === "a1");
    data.sharedNodes = [{ nodeId: remoteId, name: peer.name }];
    data.devices = [
      { ...first, name: "打印机 A1" },
      {
        ...first,
        id: scoped,
        meshNode: remoteId,
        nodeId: remoteId,
        name: "打印机 A1 · " + peer.name,
        nativeName: "打印机 A1",
        meshHost: peer.name,
        meshOnline: true,
        progress: 23,
      },
    ];
    return r.fulfill({ json: data });
  });
  await page.route("**/manage/devices", async (r) => {
    const actual = await (await r.fetch()).json();
    return r.fulfill({ json: { ...actual, demo: false, devices: locals } });
  });
  await page.route("**/manage/discover", (r) =>
    r.fulfill({ json: { devices: [], scanning: false, unavailable: [] } }),
  );
  await page.route("**/manage/nodes", async (r) => {
    const [host] = await (await r.fetch()).json();
    const sharing = mixed ? {
      ...state,
      peers: [{
        ...peer,
        devices: [...peer.devices, {id: "mill", name: "旧机床", kind: "cnc", online: true}],
        detail: {
          ...host, local: false, nodeId: remoteId, name: peer.name, sharing: undefined,
          devices: {configured: 2, online: 2, offline: 0, issues: 1, disabled: 0},
        },
      }],
    } : state;
    return r.fulfill({
      json: [
        { ...host, name: "本地主机", locationName: "东区", sharing },
      ],
    });
  });
  await page.route("**/manage/mesh", (r) =>
    r.fulfill({ json: { ...state, peers: [], enabled: false } }),
  );
  page.on("request", (r) => {
    const path = new URL(r.url()).pathname;
    if (path === "/manage/mesh" || r.method() !== "GET") requests.push(path);
  });
  await page.goto("/#settings");
  const map = page.getByRole("region", { name: "网络拓扑图" });
  await expect(map.locator(".map-host")).toHaveCount(2);
  await expect(map.locator(".map-leaf")).toHaveCount(3);
  return { map, peer, state, requests };
}
test("a mixed legacy map cannot assign the mill's alarm to a printer", async ({ page }) => {
  const { map } = await setup(page, true);
  await expect(map).not.toContainText("旧机床");
  await map.locator(".map-host").filter({ hasText: "西区工作站" }).click();
  const dialog = page.getByRole("dialog", { name: "主机详情" });
  await expect(dialog.locator(".counts b")).toHaveText(["1", "1", "0", "—", "0"]);
  await expect(dialog).not.toContainText("旧机床");
});
test("one map shows direct ownership; only local host details have sharing controls", async ({
  page,
}) => {
  const { map, requests } = await setup(page);
  await expect(page.getByRole("tab")).toHaveText([
    "工作室",
    "看板外观",
    "智能体",
    "关于",
  ]);
  await expect(page.getByRole("heading", { name: "设置" })).toBeVisible();
  const sharing = page.getByRole("region", { name: "共享实验室" });
  await expect(sharing).toHaveCount(0);
  await expect(map.locator(".wires path.vpn")).toHaveCount(1);
  await expect(map.locator(".wires path:not(.vpn)")).toHaveCount(3);
  await expect(map.locator(".wires path.down")).toHaveCount(1);
  await expect(map.getByRole("button", { name: /工位 02/ })).toContainText(
    "停用",
  );
  await map.locator(".map-host").filter({ hasText: "西区工作站" }).click();
  const dialog = page.getByRole("dialog", { name: "主机详情" });
  await expect(dialog).toContainText("仅查看");
  await expect(dialog.getByRole("button", { name: "编辑名称" })).toHaveCount(0);
  await expect(sharing).toHaveCount(0);
  // Viewing a host must not launch a workspace-wide device survey.
  expect(requests).toEqual([]);
  await dialog.getByRole("button", { name: "管理本机共享" }).click();
  await expect(sharing).toBeVisible();
  await expect(dialog.locator(".resources")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await map.locator(".map-host").filter({hasText:"本地主机"}).click();
  await expect(sharing).toBeVisible();
  await expect(dialog).toContainText("本地主机");
  expect(requests).toContain("/manage/mesh");
  expect(requests.every((v) => v === "/manage/mesh")).toBe(true);
});
test("matching printer IDs on different hosts target the correct dashboard and editor", async ({
  page,
}) => {
  const { map, requests } = await setup(page);
  await map.getByRole("button", { name: /打印机 A1 · 本地主机/ }).click();
  await expect(page.getByLabel("IP 地址")).toHaveValue("192.0.2.11");
  await expect(page.getByRole("button", { name: "管理模板" })).toBeVisible();
  await page.keyboard.press("Escape");
  await map.getByRole("button", { name: /打印机 A1 · 西区工作站/ }).click();
  const detail = page.getByRole("dialog", { name: "设备详情" });
  await expect(detail).toContainText("西区工作站");
  await expect(detail.getByLabel("IP 地址")).toHaveCount(0);
  await detail.getByRole("button", { name: "查看设备" }).click();
  await expect(page).toHaveURL(
    new RegExp("#" + encodeURIComponent(scoped) + "$"),
  );
  await expect(page.locator(".task-progress")).toContainText("23%");
  expect(requests).toEqual([]);
});
test("stale peers lose live actions and changed identities lose their device lists", async ({
  page,
}) => {
  const { map, peer } = await setup(page);
  Object.assign(peer, {
    lastHost: {
      nodeId: peer.node,
      name: peer.name,
      locationName: "西区",
      hardware: { model: "Raspberry Pi 5", os: "Debian", arch: "arm64", cores: 4 },
    },
  });
  peer.online = peer.connected = false;
  await expect(
    map.locator(".map-host").filter({ hasText: peer.name }),
  ).toContainText("离线", { timeout: 7000 });
  await map.getByRole("button", { name: /打印机 A1 · 西区工作站/ }).click();
  const detail = page.getByRole("dialog", { name: "设备详情" });
  await expect(detail).toContainText("主机离线");
  await expect(detail.getByRole("button", { name: "查看设备" })).toHaveCount(0);
  await page.keyboard.press("Escape");
  const host = page.getByRole("dialog", { name: "主机详情" });
  await expect(host).toContainText("上次收到");
  await expect(host).toContainText("Raspberry Pi 5 · Debian");
  await expect(host.locator('.hardware [data-host-icon="pi:linux"]')).toBeVisible();
  await expect(host.getByText("管理此主机")).toHaveCount(0);
  peer.changed = true;
  await expect(host).toContainText("身份已变化", { timeout: 7000 });
  await expect(host.locator(".peer-device")).toHaveCount(0);
  await expect(host).not.toContainText("Raspberry Pi 5");
  await page.keyboard.press("Escape");
  await expect(map.locator(".map-leaf")).toHaveCount(2);
});
test("map controls preserve focus and ownership across small viewports and list filtering", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.setViewportSize({ width: 1440, height: 920 });
  const { map } = await setup(page);
  await map.getByRole("button", { name: "放大" }).click();
  await expect(map.locator("output")).toHaveText("120%");
  const board = map.locator(".board");
  const frame = await board.boundingBox();
  const offset = await board.evaluate((el) => el.scrollLeft);
  await page.mouse.move(frame!.x + 95, frame!.y + 45);
  await page.mouse.down();
  await page.mouse.move(frame!.x + 35, frame!.y + 40, { steps: 5 });
  await page.mouse.up();
  expect(await board.evaluate((el) => el.scrollLeft)).toBeGreaterThan(offset);
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await map.getByRole("button", { name: "重置视图" }).click();
  await expect(map.locator("output")).toHaveText("100%");
  const input = map.getByRole("searchbox");
  await input.fill("192.0.2.12");
  await expect(map.getByRole("button", { name: /工位 02/ })).toBeVisible();
  await expect(map.locator(".group-title")).toHaveCount(1);
  await input.fill("未记录的地址");
  await expect(map).toContainText("没有找到匹配");
  await input.press("Escape");
  await expect(page).toHaveURL(/#settings$/);
  await expect(map.locator(".board")).toBeVisible();
  await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 740 });
    await expect(map.locator(".board.compact")).toBeVisible();
    await expect(map.locator(".zoom")).toHaveCount(0);
    const remote = map.getByRole("button", { name: /打印机 A1 · 西区工作站/ });
    await remote.click();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "关闭" })
      .click();
    await expect(remote).toBeFocused();
    await map.getByRole("button", { name: "列表", exact: true }).click();
    await expect(map.locator(".group-title")).toHaveCount(2);
    await expect(map.locator(".map-row.choice")).toHaveCount(3);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBe(width);
    await map.getByRole("button", { name: "拓扑", exact: true }).click();
  }
  await page.setViewportSize({ width: 1440, height: 800 });
  await expect(map.locator(".board:not(.compact)")).toBeVisible();
  await expect(map.locator(".map-leaf")).toHaveCount(3);
  expect(errors).toEqual([]);
});

test("a missing host report still leaves local connections editable", async ({
  page,
}) => {
  await page.route("**/manage/nodes", (r) => r.fulfill({ status: 503 }));
  await page.route("**/manage/devices", async (r) => {
    const config = await (await r.fetch()).json();
    return r.fulfill({
      json: {
        ...config,
        devices: [
          {
            id: "bench",
            name: "工作台",
            templateId: "princiao-smart-2-pro",
            host: "192.0.2.81",
            enabled: true,
          },
        ],
      },
    });
  });
  await page.goto("/#settings");
  await expect(page.getByRole("alert")).toContainText("节点连接中断");
  await page
    .getByRole("region", { name: "本机设备" })
    .getByRole("button", { name: /工作台/ })
    .click();
  await expect(page.getByLabel("IP 地址")).toHaveValue("192.0.2.81");
  await page.keyboard.press("Escape");
  await page.unroute("**/manage/nodes");
  await page.getByRole("button", { name: "重试" }).click();
  await expect(page.locator(".map-leaf")).toContainText("工作台");
});
