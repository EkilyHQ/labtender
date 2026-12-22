import { test, expect, type Page } from "@playwright/test";

// A refresh can still be fetching when the last UI assertion completes.
// Finish intercepted requests before Playwright disposes their responses.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const node = "e".repeat(32);
const now = 1797320100;
const profile = {
  nodeId: node,
  name: "共享工作站",
  locationName: "西区",
  studioName: "实验室",
  version: "0.23.0",
  local: false,
  role: "shared",
  updated: now,
  tailscale: "Running",
  hardware: { model: "ThinkPad", os: "Windows 11", arch: "AMD64", cores: 8 },
  system: {
    cpu: 6,
    ram: 52,
    disk: 40,
    temperature: null,
    uptime: 3900,
    memoryUsedMB: 532,
    memoryAvailableMB: 492,
    memoryMB: 1024,
    diskGB: 100,
    diskFreeGB: 60,
    diskUsedGB: 40,
  },
  devices: { configured: 1, online: 1, offline: 0, issues: 0, disabled: 0 },
  software: {
    phase: "available",
    supported: true,
    auto: false,
    latest: "0.24.0",
    checked: now - 600,
    failed: false,
  },
  sync: { files: 17, size: 10485760, private: false, photos: 0 },
};
const sample = {
  name: "西区电脑",
  node,
  connected: true,
  online: true,
  requesting: true,
  changed: false,
  devices: [{ id: "demo", name: "远程相机", kind: "generic", online: true }],
  support: "available",
  detail: profile,
  copy: {
    phase: "syncing",
    done: 50,
    total: 100,
    lastSync: now - 300,
    versions: 2,
    recoverable: true,
  },
};
async function open(page: Page, peer: object, local = false) {
  await page.addInitScript(() =>
    Object.assign(window, { EventSource: class {} }),
  );
  await page.route("**/manage/nodes", async (route) => {
    const [host] = await (await route.fetch()).json();
    return route.fulfill({
      json: [
        {
          ...host,
          name: "本地主机",
          sync: {
            ...profile.sync,
            used: 1024,
            limit: 2147483648,
            copies: [
              {
                name: "西区电脑",
                node,
                phase: "current",
                recoverable: true,
                lastSync: now - 60,
                versions: 2,
              },
            ],
          },
          sharing: {
            enabled: true,
            ready: true,
            mismatch: false,
            peers: [peer],
          },
        },
      ],
    });
  });
  await page.goto("/#settings");
  await page
    .locator(".map-host")
    .filter({ hasText: local ? "本地主机" : "西区电脑" })
    .click();
  return page.getByRole("dialog", { name: "主机详情" });
}
for (const width of [320, 390, 1360]) {
  test(
    "studio health contains quality, both replica directions and private diagnostics " +
      width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      await page.route("**/api/v1/overview", async (r) => {
        const data = await (await r.fetch()).json();
        data.demo = false;
        data.devices[0].readings.wifiDbm = -65;
        data.sharedNodes = [{ nodeId: node, name: sample.name }];
        data.viewScope = "private-studio";
        await r.fulfill({ json: data });
      });
      const sheet = await open(page, {
        ...sample,
        transport: "lan",
        syncAge: 1,
      });
      await expect(sheet).toBeVisible();
      await page.keyboard.press("Escape");
      let count = 0;
      await page.route("**/api/v1/files", (r) =>
        ++count === 1
          ? r.fulfill({ status: 502, json: { detail: "private_token_123" } })
          : r.fulfill({ json: { items: [] } }),
      );
      await page.evaluate(() => {
        location.hash = "files";
      });
      await expect.poll(() => count).toBe(2);
      await expect(page.getByRole("alert")).toHaveCount(0);
      await expect(page.locator("main")).not.toContainText(
        /502|private_token_123|同步详情/,
      );
      await page.evaluate(() => {
        location.hash = "settings";
      });
      await expect(page.getByRole("tab", { name: "工作室" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      await page.getByRole("button", { name: "运行状况" }).click();
      const health = page.getByRole("region", { name: "工作室运行状况" });
      await expect(health).toContainText("-65 dBm");
      await expect(health).toContainText("局域网直连");
      await expect(health).toContainText("可恢复");
      await health.locator("summary").filter({ hasText: "西区电脑" }).click();
      await expect(
        health.getByRole("progressbar", { name: "同步到本机" }),
      ).toHaveAttribute("value", "50");
      await health.locator("summary").filter({ hasText: "诊断日志" }).click();
      await expect(health.locator("ol")).toContainText("HTTP 502");
      await expect(health.locator("ol")).toContainText("重试后恢复");
      await expect(health.locator("ol")).not.toContainText(
        /private_token_123|api\/v1/,
      );
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(width);
      expect(
        await health.evaluate((el) => el.scrollWidth - el.clientWidth),
      ).toBeLessThanOrEqual(1);
      await health.getByRole("button", { name: "查看计算任务" }).click();
      await expect(
        page.getByRole("button", { name: "计算中心" }),
      ).toHaveAttribute("aria-pressed", "true");
    },
  );
}

test("matching device IDs from separate hosts keep their own live status", async ({
  page,
}) => {
  await page.route("**/api/v1/overview", async (route) => {
    const data = await (await route.fetch()).json();
    const printer = data.devices.find((d: { kind: string }) => d.kind === "3d");
    data.devices = [
      { ...printer, id: "demo", online: true, state: "RUNNING", progress: 21 },
      {
        ...printer,
        id: "@" + node + ":demo",
        online: true,
        state: "RUNNING",
        calibration: false,
        progress: 62,
      },
    ];
    await route.fulfill({ json: data });
  });
  const sheet = await open(page, sample);
  await expect(sheet.locator(".peer-device")).toContainText("打印中 · 62%");
  await expect(sheet.locator(".peer-device")).not.toContainText("21%");
});

test("remote host uses local metrics layout and shows direction, prior recovery and remote update status", async ({
  page,
}) => {
  const sheet = await open(page, sample);
  await expect(sheet.locator(".resources > div")).toHaveCount(3);
  await expect(sheet).toContainText("Windows 11");
  await expect(sheet).toContainText("可更新至 v0.24.0");
  await expect(sheet).toContainText("1 小时 5 分钟");
  await expect(sheet.getByText("编辑名称")).toHaveCount(0);
  await expect(sheet.locator(".software")).toHaveCount(0);
  await expect(sheet.locator(".replicas b")).toContainText("西区电脑");
  await expect(
    sheet.getByRole("progressbar", { name: "同步到本机" }),
  ).toHaveAttribute("value", "50");
  await expect(sheet.locator(".replicas")).toContainText("17 个 3MF");
  await expect(sheet.locator(".replicas")).toContainText("已有版本可恢复");
  await sheet.getByRole("button", { name: /远程相机/ }).click();
  await expect(page.getByRole("dialog", { name: "设备详情" })).toContainText(
    "西区电脑",
  );
  await page.keyboard.press("Escape");
  await expect(sheet).toBeVisible();
});
for (const [scenario, peer, match] of [
  [
    "旧版本确认空清单",
    {
      ...sample,
      support: "unsupported",
      devices: [],
      detail: undefined,
      copy: { phase: "unsupported" },
    },
    ["版本暂不支持", "暂无共享设备"],
  ],
  [
    "未上报",
    {
      ...sample,
      devices: undefined,
      support: undefined,
      detail: undefined,
      copy: undefined,
    },
    ["尚未收到设备清单", "等待主机上报"],
  ],
  [
    "离线保留最后副本",
    {
      ...sample,
      online: false,
      connected: false,
      copy: { ...sample.copy, phase: "offline" },
    },
    ["主机离线", "来自上次上报", "已有版本可恢复"],
  ],
  [
    "旧副本容量预警",
    {
      ...sample,
      copy: {
        ...sample.copy,
        phase: "space",
        required: 10485760,
        available: 1024,
      },
    },
    ["存储空间不足", "本次需 10 MiB", "已有版本可恢复"],
  ],
  ["身份变动", { ...sample, changed: true }, ["连接身份已变化"]],
] as const) {
  test("narrow details · " + scenario, async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 750 });
    await page.emulateMedia({ colorScheme: "dark" });
    const sheet = await open(page, peer);
    for (const text of match) await expect(sheet).toContainText(text);
    if (!peer.devices || peer.changed)
      await expect(sheet).not.toContainText("暂无共享设备");
    if (peer.changed) {
      await expect(sheet).not.toContainText("Windows 11");
      await expect(sheet).not.toContainText("远程相机");
      await expect(sheet.locator(".replicas")).toHaveCount(0);
    }
    expect(
      await sheet
        .locator(".sheet-content")
        .evaluate((el) => el.scrollWidth <= el.clientWidth),
    ).toBe(true);
  });
}
test("local download source uses an opaque choice, retains the last selection on failure and locks during scheduling", async ({
  page,
}) => {
  const status = {
    source: "github",
    current: "0.23.0",
    phase: "available",
    latest: { version: "0.24.0", size: 20000, notes: "维护更新" },
    supported: true,
    auto: false,
    checked: now - 60,
    failed: false,
    error: "",
    reason: "",
  };
  const writes: unknown[] = [];
  await page.route("**/manage/software", (r) => {
    if (r.request().method() === "POST") {
      const body = r.request().postDataJSON();
      writes.push(body);
      if (body.source === "ghproxy") return r.fulfill({ status: 409 });
      if (body.action === "source") status.source = body.source;
      if (body.action === "install") status.phase = "waiting";
    }
    return r.fulfill({ json: status });
  });
  await page.setViewportSize({ width: 355, height: 760 });
  const sheet = await open(page, sample, true);
  await expect(sheet.locator(".replicas")).toContainText("本机副本占用");
  await expect(sheet.locator(".replicas")).toContainText("2 GiB");
  const select = sheet.getByLabel("下载源");
  await expect(select).toHaveValue("github");
  await select.selectOption("ghfast");
  await expect(select).toHaveValue("ghfast");
  await expect(sheet.locator(".software")).toContainText(
    "校验值始终从 GitHub 官方获取",
  );
  await select.selectOption("ghproxy");
  await expect(sheet).toContainText("未能确认下载源变更");
  await expect(select).toHaveValue("ghfast");
  await sheet.getByRole("button", { name: "更新本机" }).click();
  await expect(select).toBeDisabled();
  expect(writes).toEqual([
    { action: "source", source: "ghfast" },
    { action: "source", source: "ghproxy" },
    { action: "install", version: "0.24.0" },
  ]);
  expect(
    await sheet
      .locator(".sheet-content")
      .evaluate((el) => el.scrollWidth <= el.clientWidth),
  ).toBe(true);
});

test("workspace host controls are scoped and require an explicit fresh confirmation", async ({
  page,
}) => {
  let trial = false;
  const writes: string[] = [];
  const root = "/manage/mesh/peer/" + node + "/manage/host/" + node + "/";
  await page.route("**" + root + "*", async (route) => {
    const path = new URL(route.request().url()).pathname.slice(root.length);
    if (path === "plugins") return route.fulfill({ json: [] });
    if (path === "devices")
      return route.fulfill({
        json: await (await page.request.get("/manage/devices")).json(),
      });
    if (path === "software")
      return route.fulfill({
        json: {
          current: "0.31.5",
          supported: true,
          phase: "idle",
          auto: false,
          checked: 0,
        },
      });
    if (path === "network") {
      const body = route.request().postDataJSON();
      writes.push(body.action);
      if (body.action === "keep") expect(body.receipt).toBe("current");
      trial = body.action === "overlayOnly";
    }
    return route.fulfill({
      json: {
        nodeId: node,
        name: profile.name,
        locationName: "西区",
        revision: "r",
        lanEnabled: !trial,
        overlayOnly: trial,
        canOverlayOnly: true,
        ...(trial ? { seconds: 58, receipt: "current" } : {}),
      },
    });
  });
  const sheet = await open(page, { ...sample, managedMember: true });
  await expect(sheet.locator(".resources")).toBeVisible();
  const gallery = process.env.LAB_GALLERY;
  if (gallery === "before") {
    await sheet.getByText("管理本机共享").scrollIntoViewIfNeeded();
  } else {
    await sheet.getByText("管理此主机").click();
    await expect(sheet.getByText(/添加设备到/)).toBeVisible();
    await sheet.getByText("仅 Tailscale", { exact: true }).click();
    await expect(sheet.getByText("保留新设置")).toBeEnabled();
    await sheet.locator(".software").scrollIntoViewIfNeeded();
  }
  if (gallery)
    await sheet.screenshot({
      path: "artifacts/gallery/" + gallery + "-host.png",
      animations: "disabled",
    });
  if (gallery !== "before") {
    await sheet.getByText("保留新设置").click();
    await expect(sheet.getByText("保留新设置")).toHaveCount(0);
    expect(writes).toEqual(["overlayOnly", "keep"]);
    await sheet.getByText(/添加设备到/).click();
    await expect(page.getByRole("region", { name: "设备配置" })).toContainText(
      "共享工作站",
    );
  }
  if (gallery) {
    await page.goto("/#settings");
    await page.reload();
    await page.getByRole("tab", { name: "智能体" }).click();
    await expect(page.locator(".agent code").nth(1)).toBeVisible();
    await page.locator(".agent").screenshot({
      path: "artifacts/gallery/" + gallery + "-mcp.png",
      animations: "disabled",
    });
  }
});

for (const width of [390, 1400]) {
  test(
    "remote plugin changes stay on the selected member " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      const root = "/manage/mesh/peer/" + node + "/manage/host/" + node + "/";
      const writes: string[] = [];
      let mode = "unsupported";
      let localWrites = 0;
      await page.route("**/manage/plugins", (route) => {
        if (route.request().method() === "POST") localWrites++;
        return route.fulfill({ json: [] });
      });
      await page.route("**" + root + "*", (route) => {
        const path = new URL(route.request().url()).pathname.slice(root.length);
        if (path === "plugins") {
          if (mode === "unsupported") return route.fulfill({ status: 404 });
          if (mode === "empty") return route.fulfill({ json: [] });
          if (route.request().method() === "POST") {
            const data = route.request().postDataJSON();
            expect(data.id).toBe("bed-inspector");
            writes.push(data.action);
            mode = data.action;
          }
          return route.fulfill({
            json: [
              {
                id: "bed-inspector",
                name: "清床辅助判断",
                capability: "bed-infer",
                version: "1.0.0",
                installed: true,
                available: true,
                busy: mode === "busy",
                enabled: mode === "enable",
              },
            ],
          });
        }
        return route.fulfill({
          json:
            path === "software"
              ? { current: "0.31.6", supported: true, phase: "idle" }
              : path === "devices"
                ? { devices: [], profiles: [] }
                : { nodeId: node, name: profile.name, lanEnabled: true },
        });
      });
      const sheet = await open(page, { ...sample, managedMember: true });
      await sheet.getByText("管理此主机").click();
      const pane = sheet.locator(".extensions");
      const refresh = pane.getByRole("button", { name: "刷新插件列表" });
      await expect(pane).toContainText("支持插件管理");
      mode = "empty";
      await refresh.click();
      await expect(pane).toContainText("没有可管理的插件");
      mode = "busy";
      await refresh.click();
      const enable = pane.getByRole("button", { name: "启用", exact: true });
      await expect(enable).toBeDisabled();
      mode = "disable";
      await refresh.click();
      await enable.click();
      await pane.getByRole("button", { name: "停用", exact: true }).click();
      await expect(enable).toBeEnabled();
      expect(writes).toEqual(["enable", "disable"]);
      expect(localWrites).toBe(0);
      expect(
        await sheet
          .locator(".remote-control")
          .evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
      ).toBeTruthy();
    },
  );
}
