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
  const select = sheet.getByLabel("安装包下载源");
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
