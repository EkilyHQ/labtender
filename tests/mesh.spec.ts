import { test, expect, type Page } from "@playwright/test";

const node = "b".repeat(32);
const peer = {
  id: "desk",
  name: "Studio-West",
  key: "bc9802faaf1934a6".repeat(4),
  node,
  approved: false,
  requesting: true,
  connected: false,
  online: true,
  changed: false,
};
const root = "/manage/mesh/peer/" + node;
const scoped = "@" + node + ":a1";

async function lab(page: Page, mode: "empty" | "paired" | "offline" = "empty") {
  const requests: { path: string; body?: unknown }[] = [];
  const source = await (await page.request.get("/api/v1/overview")).json();
  const first = source.devices.find((d: { id: string }) => d.id === "a1");
  const queue = {
    revision: 2,
    items: [
      { id: 1, task: "定位板", plate: 1, record: null, seconds: 1800 },
      { id: 2, task: "面板", plate: 1, record: null, seconds: 2400 },
    ],
  };
  const local = {
    ...first,
    name: "Bambu Lab A1",
    canReprint: true,
    printQueue: { revision: 0, items: [] },
  };
  const other = {
    ...local,
    name: "Bambu Lab A1 · " + peer.name,
    id: scoped,
    meshHost: peer.name,
    nativeName: local.name,
    task: "Desk Organizer",
    nodeId: node,
    meshNode: node,
    meshOnline: true,
    progress: 37,
    canReprint: true,
    printQueue: queue,
    ...(mode === "offline"
      ? {
          online: false,
          state: "OFFLINE",
          connection: "offline",
          printQueue: null,
          meshOnline: false,
          jobId: null,
          canReprint: false,
        }
      : {}),
  };
  const data = {
    ...source,
    demo: false,
    devices: mode === "empty" ? [] : [local, other],
    sharedNodes: mode === "paired" ? [{ nodeId: node, name: peer.name }] : [],
  };
  let status = {
    enabled: false,
    ready: false,
    mismatch: false,
    name: "Lab-PC",
    key: "935f8d384420f973".repeat(4),
    peers: [] as (typeof peer)[],
  };
  await page.addInitScript(() =>
    Object.assign(window, { EventSource: class {} }),
  );
  await page.route("**/manage/devices", async (r) => {
    const v = await (await r.fetch()).json();
    return r.fulfill({
      json: { ...v, windows: true, demo: false, devices: [] },
    });
  });
  await page.route("**/manage/mesh", (r) => {
    if (r.request().method() === "POST") {
      const body = r.request().postDataJSON();
      requests.push({ path: "/manage/mesh", body });
      if (body.action === "enable") status.enabled = true;
      if (body.action === "pair")
        status.peers = [{ ...peer, approved: true, connected: true }];
      if (body.action === "remove") status.peers = [];
      if (body.action === "disable") status.enabled = false;
    }
    return r.fulfill({ json: status });
  });
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: true } }),
  );
  await page.route("**/manage/mesh/peer/**", (r) => {
    const req = r.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const body = req.method() === "POST" ? req.postDataJSON() : undefined;
    requests.push({ path, body });
    if (path === root + "/api/v1/print-timeline")
      return r.fulfill({ json: { items: [], nodeId: node } });
    if (path === root + "/api/v1/print-history")
      return r.fulfill({ json: { items: [], more: false } });
    if (path === root + "/manage/reprint/queue")
      return r.fulfill({
        json: { revision: 3, items: queue.items.slice().reverse() },
      });
    if (path === root + "/manage/speed")
      return r.fulfill({ status: 202, json: { pending: true } });
    return r.fulfill({ status: 404, json: {} });
  });
  return { status, requests, data };
}

test("Windows onboarding and mutual pairing, including an offline Tailscale client", async ({
  page,
}) => {
  const { status, requests } = await lab(page);
  await page.goto("/#settings");
  await expect(page.getByText("连接你的设备")).toBeVisible();
  await page.getByRole("button", { name: "连接实验室" }).click();
  const panel = page.getByRole("region", { name: "共享实验室" });
  await expect(
    panel.getByRole("link", { name: "安装 Tailscale" }),
  ).toHaveAttribute("href", /^https:\/\/tailscale\.com\//);
  await expect(panel.getByText("开启发现")).toHaveCount(0);
  status.ready = true;
  await panel.getByRole("button", { name: "开启发现" }).click();
  await expect(panel.getByText(/正在寻找/)).toBeVisible();
  status.peers = [{ ...peer }];
  await expect(panel.getByText("邀请你配对")).toBeVisible();
  await panel.getByRole("button", { name: "配对", exact: true }).click();
  const dialog = panel.getByRole("dialog");
  await expect(dialog).toContainText("BC98 02FA AF19 34A6");
  await expect(dialog).toContainText("现场画面");
  await dialog.getByText("取消").click();
  expect(requests.map((r) => r.body)).toEqual([{ action: "enable" }]);
  await panel.getByRole("button", { name: "配对", exact: true }).click();
  await dialog.getByRole("button", { name: "确认配对" }).click();
  await expect(panel.getByText("已连接", { exact: true })).toBeVisible();
  expect(requests[1].body).toEqual({
    action: "pair",
    id: peer.id,
    node,
    key: peer.key,
  });
  await panel.getByText("解除配对").click();
  await dialog.getByText("确认解除").click();
  await expect(panel.getByText(peer.name)).toHaveCount(0);
  expect(requests[2].body).toEqual({
    action: "remove",
    id: peer.id,
    node,
    key: peer.key,
  });
});

test("narrow pairing UI keeps stale or changed identities from being accepted", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 740 });
  const { status, requests } = await lab(page);
  Object.assign(status, {
    enabled: true,
    ready: true,
    peers: [{ ...peer, name: "Very-long-workstation-name-that-must-wrap" }],
  });
  await page.goto("/#settings");
  await page.locator(".map-host").first().click();
  const panel = page.getByRole("region", { name: "共享实验室" });
  await panel.getByRole("button", { name: "配对", exact: true }).click();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
  expect(
    await panel
      .getByRole("dialog")
      .evaluate((el) => el.scrollWidth - el.clientWidth),
  ).toBe(0);
  status.peers = [{ ...peer, key: "f".repeat(64) }];
  await expect(page.getByRole("button", { name: "确认配对" })).toBeDisabled();
  await page.keyboard.press("Escape");
  status.peers = [{ ...peer, approved: true, changed: true }];
  await expect(panel.getByText("身份有变", { exact: true })).toBeVisible();
  await expect(
    panel.getByRole("button", { name: "配对", exact: true }),
  ).toHaveCount(0);
  expect(requests).toEqual([]);
});

test("a second A1 with the same device ID uses only its own queue, history, timeline and speed endpoint", async ({
  page,
}) => {
  const { requests } = await lab(page, "paired");
  const unexpected: string[] = [];
  const bedLists: unknown[] = [];
  page.on("request", (r) => {
    const path = new URL(r.url()).pathname;
    if (path === "/manage/bed/list") bedLists.push(r.postDataJSON());
    else if (r.method() === "POST" && !path.startsWith(root + "/"))
      unexpected.push(r.url());
  });
  await page.goto("/");
  await expect(page.locator(".gantt")).toContainText(peer.name);
  await expect
    .poll(() =>
      requests.some((v) => v.path === root + "/api/v1/print-timeline"),
    )
    .toBeTruthy();
  await page
    .locator("aside button")
    .filter({ hasText: peer.name })
    .last()
    .click();
  await expect(page.locator(".printer-head h1")).toContainText(peer.name);
  await expect(page.getByRole("button", { name: "新建任务" })).toBeVisible();
  await expect
    .poll(() => requests.some((v) => v.path === root + "/api/v1/print-history"))
    .toBeTruthy();
  const list = page.getByRole("region", { name: "打印队列" });
  await list.getByLabel("上移第 2 项").click();
  await expect
    .poll(() => requests.find((v) => v.path.endsWith("/reprint/queue"))?.body)
    .toEqual({ device: "a1", entry: 2, position: 0, revision: 2 });
  await page.getByRole("slider", { name: "打印速度" }).press("ArrowRight");
  await expect
    .poll(() => requests.find((v) => v.path.endsWith("/speed"))?.body)
    .toMatchObject({ id: "a1", level: 3 });
  await page.goto("/#a1");
  await expect(page.locator(".printer-head h1")).toHaveText("Bambu Lab A1");
  await expect(list).toHaveCount(0);
  expect(bedLists).toEqual([{ device: "a1" }]);
  expect(unexpected).toEqual([]);
});

test("losing the remote host never enables controls on its local namesake", async ({
  page,
}) => {
  const { requests } = await lab(page, "offline");
  await page.goto("/#" + encodeURIComponent(scoped));
  await expect(page.locator(".printer-head h1")).toContainText(peer.name);
  await expect(page.locator(".printer-head")).toContainText("更新于");
  await expect(page.locator(".printer-head")).not.toContainText("主机离线");
  await expect(page.getByRole("button", { name: "新建任务" })).toHaveCount(0);
  await expect(page.getByRole("slider", { name: "打印速度" })).toHaveCount(0);
  expect(requests.filter((v) => v.body)).toEqual([]);
});

test("unified file hashes retain each host’s record and open a content-addressed download", async ({
  page,
}) => {
  await lab(page, "paired");
  const file = {
    sha256: "c".repeat(64),
    size: 4567,
    uses: [
      {
        kind: "archive",
        device: "a1",
        printer: "Bambu Lab A1",
        record: 7,
        plate: 1,
        task: "本地原件",
        filename: "cover.gcode.3mf",
        at: 1760000000,
        open: false,
      },
    ],
  };
  const copied = {
    ...file,
    uses: [
      file.uses[0],
      {
        ...file.uses[0],
        task: "第二台打印机的任务",
        device: scoped,
        printer: "Bambu Lab A1 · " + peer.name,
      },
    ],
  };
  await page.route("**/api/v1/files", (r) =>
    r.fulfill({
      json: { items: [copied] },
    }),
  );
  await page.goto("/#files");
  const filter = page.getByLabel("筛选设备");
  await expect(filter.locator("option")).toHaveCount(3);
  await expect(page.locator(".file-grid button.file")).toHaveCount(1);
  await filter.selectOption(scoped);
  await page.locator("button.file").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(peer.name);
  await expect(dialog).toContainText("本地原件");
  await expect(
    dialog.getByRole("link", { name: "下载原文件" }),
  ).toHaveAttribute(
    "href",
    "/manage/files/library/" + file.sha256 + "/1/download",
  );
  await expect(dialog.getByText("第二台打印机的任务")).toBeVisible();
  const hit = page.waitForRequest("**" + root + "/api/v1/print-history/7");
  await dialog.getByText("第二台打印机的任务").click();
  await hit;
});

test("unidentified materials with duplicate keys stay distinct and searchable without exposed routing", async ({
  page,
}) => {
  await lab(page, "paired");
  const {
    items: [item],
  } = await (await page.request.get("/api/v1/materials")).json();
  await page.route("**/api/v1/materials", (r) =>
    r.fulfill({
      json: {
        nodeId: r.request().url().includes(root) ? node : "a".repeat(32),
        items: [
          {
            ...item,
            identified: false,
            nodeId: r.request().url().includes(root) ? node : "a".repeat(32),
          },
        ],
        ribbons: [],
      },
    }),
  );
  await page.goto("/#materials");
  await expect(page.locator("button.supply")).toHaveCount(2);
  await page.getByRole("searchbox").fill("Studio-West");
  await expect(page.locator("button.supply")).toHaveCount(1);
  await page.locator("button.supply").click();
  await expect(page.getByRole("dialog")).not.toContainText(peer.name);
});

test("Windows discovers all templates and never auto-saves a discovery", async ({
  page,
}) => {
  await lab(page);
  const discovery: unknown[] = [];
  const mutations: string[] = [];
  let devices = [
    {
      driver: "bambu",
      model: "N6",
      templates: ["bambu-x2d"],
      host: "192.168.7.26",
      serial: "ABC00000087654",
    },
    {
      driver: "udp-status",
      templates: ["makera-cnc"],
      host: "192.168.7.43",
      name: "工作台",
    },
  ];
  await page.route("**/manage/discover", (r) => {
    discovery.push(r.request().postDataJSON());
    return r.fulfill({ json: { devices, scanning: false, unavailable: [] } });
  });
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().match(/\/manage\/(save|test)$/))
      mutations.push(req.url());
  });
  await page.goto("/#settings");
  await page.getByRole("button", { name: "添加设备", exact: true }).click();
  const picker = page.locator("fieldset select").first();
  for (const id of [
    "bambu-a1",
    "bambu-x2d",
    "princiao-smart-2-pro",
  ]) {
    await expect(picker.locator('option[value="' + id + '"]')).toHaveCount(1);
  }
  await expect(picker).toHaveValue("bambu-a1");
  await page.locator("fieldset input[type=password]").first().fill("00000000");
  await page.getByRole("button", { name: /192\.168\.7\.26/ }).click();
  await expect(picker).toHaveValue("bambu-x2d");
  await expect(page.getByLabel("序列号", { exact: true })).toHaveValue(
    "ABC00000087654",
  );
  await expect(page.getByLabel("IP 地址", { exact: true })).toHaveValue(
    "192.168.7.26",
  );
  await expect(
    page.locator("fieldset input[type=password]").first(),
  ).toHaveValue("");
  await expect(picker.locator('option[value="makera-cnc"]')).toHaveCount(0);
  await expect(page.getByRole("button", { name: /192\.168\.7\.43/ })).toHaveCount(0);
  await expect(picker).toHaveValue("bambu-x2d");
  devices = [];
  await page.getByRole("button", { name: "重新查找设备" }).click();
  await expect(page.getByText(/没有发现新设备/)).toBeVisible();
  expect(discovery).toEqual([{ refresh: false }, { refresh: true }]);
  expect(mutations).toEqual([]);
});

test("a signed-out network client does not show a working pairing button", async ({
  page,
}) => {
  const { status } = await lab(page);
  Object.assign(status, { backend: "NeedsLogin" });
  await page.goto("/#settings");
  await page.getByRole("button", { name: "连接实验室" }).click();
  await expect(page.getByText(/请打开 Tailscale，使用受邀账号/)).toBeVisible();
  await expect(page.getByRole("button", { name: "开启发现" })).toHaveCount(0);
});

test("an older member still routes its photo card without counting a retired row", async ({
  page,
}) => {
  const { data, requests } = await lab(page, "paired");
  const source = await (await page.request.get("/api/v1/overview")).json();
  data.devices = [
    source.devices.find((d: { id: string }) => d.id === "photo"),
    { id: "mill", kind: "cnc", name: "Makera CNC", online: true, panels: [], errors: [] },
  ]
    .map((device: { name: string; id: string; kind: string }) => ({
      ...device,
      id: "@" + node + ":" + device.id,
      name: device.name + " · " + peer.name,
      nativeName: device.name,
      meshHost: peer.name,
      nodeId: node,
      meshNode: node,
      meshOnline: true,
      state: device.kind === "cnc" ? "Running" : "RUNNING",
      queue: 2,
      message: "正在打印",
    }));
  await page.goto("/");
  const cards = page.locator("button.device");
  await expect(cards).toHaveCount(1);
  await expect(page.locator(".summary")).toContainText(/1\s*工作中/);
  await expect(cards.locator(".host")).toHaveCount(0);
  await expect(page.locator(".entry-host")).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText(/Makera|数控机床/);
  await cards.filter({ hasText: "Princiao" }).click();
  await expect(page.locator("main h1")).toContainText("Princiao Smart 2 Pro");
  await expect(page.getByRole("button", { name: "新建任务" })).toBeVisible();
  await expect
    .poll(() => requests.some((v) => v.path === root + "/api/v1/print-history"))
    .toBe(true);
});

test("a software update waits, can be cancelled and never manages the paired host", async ({
  page,
}) => {
  const { requests } = await lab(page, "paired");
  const state = {
    supported: true,
    current: "0.21.1",
    auto: false,
    checked: 1760000000,
    latest: {
      version: "0.22.0",
      size: 5 * 1024 ** 2,
      notes: "统一文件库\n点击文件可选择打印机。<b>普通文字</b>",
    },
    phase: "available",
    failed: false,
    reason: "",
    error: "",
  };
  const posts: unknown[] = [];
  await page.route("**/manage/software", (route) => {
    const req = route.request();
    if (req.method() === "POST") {
      const body = req.postDataJSON();
      posts.push(body);
      if (body.action === "install") {
        state.phase = "waiting";
        state.reason = "正在发送打印任务";
      } else if (body.action === "cancel") state.phase = "available";
    }
    return route.fulfill({ json: state });
  });
  await page.goto("/");
  const banner = page.getByRole("region", { name: "程序更新" });
  await expect(banner).toContainText("v0.22.0 可更新");
  await expect(banner.getByText("更新内容")).toBeVisible();
  await banner.getByText("更新内容").click();
  await expect(banner.locator(".notes")).toContainText("<b>普通文字</b>");
  await banner.getByRole("button", { name: "更新本机" }).click();
  await expect(banner).toContainText("正在发送打印任务");
  await banner.getByRole("button", { name: "取消更新" }).click();
  await expect(banner.getByText("更新本机")).toBeVisible();
  expect(posts).toEqual([
    { action: "install", version: "0.22.0" },
    { action: "cancel" },
  ]);
  expect(
    requests.some(
      (r) => r.path.startsWith(root) && r.path.includes("software"),
    ),
  ).toBe(false);
});

test("automatic program updates are off by default and independent of templates", async ({
  page,
}) => {
  await lab(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ colorScheme: "dark" });
  const state = {
    supported: true,
    current: "0.22.0",
    auto: false,
    checked: 1760000000,
    latest: null,
    phase: "idle",
    failed: false,
    reason: "",
    error: "",
  };
  const actions: unknown[] = [];
  await page.route("**/manage/software", (route) => {
    if (route.request().method() === "POST") {
      const body = route.request().postDataJSON();
      actions.push(body);
      if (body.action === "configure") state.auto = body.auto;
      if (body.action === "check")
        state.error = "无法核验官方发行版，请稍后重试。";
    }
    return route.fulfill({ json: state });
  });
  await page.goto("/#settings");
  await page.getByRole("button", { name: "连接实验室" }).click();
  const panel = page.getByRole("region", { name: "程序更新" });
  await expect(panel).toContainText("已是最新版本");
  const control = panel.getByRole("switch", { name: "自动更新" });
  await expect(control).not.toBeChecked();
  await control.click();
  await expect(control).toBeChecked();
  await panel.getByRole("button", { name: "检查更新" }).click();
  await expect(panel.getByRole("status")).toContainText("无法核验");
  expect(await panel.evaluate((e) => e.scrollWidth <= e.clientWidth + 1)).toBe(
    true,
  );
  expect(actions).toEqual([
    { action: "configure", auto: true },
    { action: "check" },
  ]);
});

test("ribbon slots merge by fingerprint and keep price selection across refresh", async ({
  page,
}) => {
  await lab(page, "paired");
  const qa = process.env.RIBBON_GALLERY;
  if (qa && process.env.BASELINE) {
    await page.route("**/assets/*", (r) =>
      r.fulfill({ path: qa + "/before" + new URL(r.request().url()).pathname }),
    );
    await page.route(
      (u) => u.pathname === "/",
      (r) => r.fulfill({ path: qa + "/before/index.html" }),
    );
  }
  const now = Date.now() / 1000;
  const row = {
    kind: "ribbon",
    name: "照片打印机色带",
    model: "Smart 2 Pro",
    device: "Princiao Smart 2 Pro",
    slot: "色带",
    type: "色带",
    remainingSupported: true,
    firstSeen: now - 80000,
    physical: "c".repeat(64),
    remaining: 100,
    remainingAt: now - 50400,
    lastSeen: now - 50400,
    loaded: false,
  };
  let local: any = { ...row, id: "1".repeat(24) },
    remote: any = {
      ...row,
      id: "2".repeat(24),
      remainingAt: now,
      lastSeen: now,
      loaded: true,
    },
    offline = false;
  await page.route("**/api/v1/materials", (r) => {
    const other = r.request().url().includes(root),
      nodeId = other ? node : "a".repeat(32);
    if (other && offline) return r.fulfill({ status: 503 });
    return r.fulfill({
      json: {
        nodeId,
        items: [],
        ribbons: [{ ...(other ? remote : local), nodeId }],
      },
    });
  });
  const saved: string[] = [];
  await page.route("**/manage/material-prices*", (r) => {
    if (r.request().method() === "POST")
      saved.push(r.request().postDataJSON().id);
    return r.fulfill({ json: { revision: "v1", amount: 30 } });
  });
  await page.goto("/#materials");
  const cards = page.locator(".supply.ribbon");
  // Both hosts describe the same printer. Wait for the latest observation,
  // not just the first response, before pinning the record for an edit.
  await expect(cards.filter({ hasText: "刚刚" })).toHaveCount(1);
  await expect(cards.filter({ hasText: peer.name })).toHaveCount(0);
  const old = qa && process.env.BASELINE;
  await expect(cards).toHaveCount(old ? 2 : 1);
  if (qa)
    await page.screenshot({ path: qa + (old ? "/before.png" : "/after.png") });
  if (old) return;
  await expect(
    page.locator(".title").filter({ hasText: "耗材库" }).first(),
  ).toContainText("色带 1 台");
  await expect(page.locator(".toggle-group")).toContainText("1 台");
  await cards.click();
  const dialog = page.getByRole("dialog");
  await dialog.locator("summary").filter({ hasText: "识别记录" }).click();
  await expect(dialog).toContainText("Studio-West");
  await expect(dialog).toContainText("14 小时前");
  if (qa)
    await page.screenshot({ animations: "disabled", path: qa + "/detail.png" });
  const refresh = async () => {
    const done = page.waitForResponse("**" + root + "/api/v1/materials");
    await page.getByLabel("刷新耗材").evaluate((b: HTMLElement) => b.click());
    await done;
  };
  local = { ...local, remainingAt: now + 1, remaining: 37, lastSeen: now + 1 };
  await refresh();
  await expect(cards).toContainText("37%");
  await dialog.getByLabel("每卷价格（元）").fill("34");
  await dialog.getByRole("button", { name: "保存", exact: true }).click();
  await expect.poll(() => saved).toEqual([remote.id]);
  await page.keyboard.press("Escape");
  offline = true;
  await refresh();
  await expect(cards).toHaveCount(1);
  offline = false;
  remote = { ...remote, remainingAt: now + 2, remaining: 0 };
  await refresh();
  await expect(cards).toContainText("0%");
  await expect(cards).toHaveCount(1);
  remote.remaining = 101;
  await refresh();
  await expect(cards).toContainText("37%");
  remote.slot = "色带 2";
  await refresh();
  await expect(cards).toHaveCount(2);
  remote.slot = "色带";
  remote.physical = "a".repeat(64);
  await refresh();
  await expect(cards).toHaveCount(2);
  delete local.physical;
  delete remote.physical;
  remote.remaining = 100;
  await refresh();
  await expect(cards).toHaveCount(2);
  local = {
    ...local,
    removed: true,
    remaining: 100,
    remainingAt: now - 50400,
    lastSeen: now - 50400,
  };
  await refresh();
  await expect(cards).toHaveCount(1);
  await page.getByText(/已移除设备的色带记录/).click();
  await expect(page.locator("details[open]")).toContainText("100%");
  if (qa) await page.screenshot({ path: qa + "/history.png" });
});

test("a fast archive cannot replace a live RFID reading or invent a live slot", async ({ page }) => {
  await lab(page, "paired");
  const now = Date.now() / 1000;
  const roll = {
    id: "1".repeat(24), identified: true, name: "PLA Basic", type: "PLA", color: "FF9016",
    device: "Bambu A1", model: "A1", slot: "AMS Lite 1", loaded: true, firstSeen: now - 3600,
    lastSeen: now, remaining: 60, remainingAt: now, remainingSupported: true,
  };
  const other = { ...roll, id: "2".repeat(24), slot: "AMS Lite 2", remaining: null,
    remainingAt: null, remainingSupported: false };
  const past = { ...roll, device: "Bambu X2D", slot: "AMS 4", loaded: false,
    remaining: 85, lastSeen: now + 120, remainingAt: now + 120, studioId: "saved-1" };
  const fallback = { ...past, id: other.id, studioId: "saved-2", remaining: 47,
    lastSeen: now - 300, remainingAt: now - 300 };
  let sameOwner = false;
  await page.route("**/api/v1/materials", (route) => {
    const remote = route.request().url().includes(root);
    return route.fulfill({ json: {
      nodeId: remote ? node : "a".repeat(32),
      items: sameOwner
        ? (remote ? [other] : [roll, { ...fallback, studioNode: node }])
        : (remote ? [past, fallback] : [roll, other]),
      ribbons: [],
    } });
  });
  const done = page.waitForResponse("**" + root + "/api/v1/materials");
  await page.goto("/#materials");
  await done;
  const before = process.env.LABTENDER_CLOCK_QA && process.env.LABTENDER_CLOCK_BASELINE;
  const cards = page.locator(".supply");
  await expect(cards).toHaveCount(2);
  await expect(cards.filter({ hasText: "47%" })).toHaveCount(1);
  const current = cards.filter({ hasText: before ? "85%" : "60%" });
  await expect(current).toHaveCount(1);
  if (process.env.LABTENDER_CLOCK_QA)
    await page.screenshot({ path: process.env.LABTENDER_CLOCK_QA + "/materials.png", animations: "disabled" });
  if (!before) {
    await expect(cards.filter({ hasText: "85%" })).toHaveCount(0);
    await current.click();
    await expect(page.getByRole("dialog")).toContainText("AMS Lite 1");
    await page.keyboard.press("Escape");
    sameOwner = true;
    const refresh = page.waitForResponse("**" + root + "/api/v1/materials");
    await page.getByLabel("刷新耗材").click();
    await refresh;
    const sensorless = cards.filter({ hasText: "47%" });
    await expect(cards).toHaveCount(2);
    await sensorless.click();
    await expect(page.getByRole("dialog")).toContainText("AMS Lite 2");
  }
});

test("identified rolls retain the latest level and original price key across hosts", async ({
  page,
}) => {
  await lab(page, "paired");
  const qa = process.env.ROLL_GALLERY,
    old = qa && process.env.BASELINE;
  if (old) {
    await page.route("**/assets/*", (r) =>
      r.fulfill({ path: qa + "/before" + new URL(r.request().url()).pathname }),
    );
    await page.route(
      (u) => u.pathname === "/",
      (r) => r.fulfill({ path: qa + "/before/index.html" }),
    );
  }
  const now = Date.now() / 1000;
  const common = {
    id: "1".repeat(24),
    name: "PLA Basic",
    type: "PLA",
    color: "FF9016",
    identified: true,
    remainingSupported: true,
    loaded: true,
    model: "A1",
    firstSeen: now - 7200,
    lastSeen: now - 300,
    remaining: 89,
    remainingAt: now - 300,
    device: "Bambu A1",
    slot: "AMS Lite 1",
    pricePerGram: 0.05,
  };
  const other = {
    ...common,
    id: "2".repeat(24),
    slot: "AMS Lite 2",
    remaining: 52,
    pricePerGram: 0.08,
  };
  const remote = {
    ...common,
    device: "Bambu X2D",
    slot: "AMS 4",
    lastSeen: now,
    remainingAt: now,
    remaining: 32,
  };
  let offline = false;
  await page.route("**/api/v1/materials", (r) => {
    const peer = r.request().url().includes(root);
    if (peer && offline) return r.fulfill({ status: 503 });
    return r.fulfill({
      json: {
        nodeId: peer ? node : "a".repeat(32),
        items: peer ? [remote] : [common, other],
        ribbons: [],
      },
    });
  });
  const saves: string[] = [];
  await page.route("**/manage/material-prices*", (r) => {
    if (r.request().method() === "POST")
      saves.push(r.request().postDataJSON().id);
    return r.fulfill({ json: { amount: 65, revision: "v1" } });
  });
  await page.goto("/#materials");
  const cards = page.locator(".supply");
  await expect(cards.filter({ hasText: "32%" })).toHaveCount(1);
  await expect(cards).toHaveCount(old ? 3 : 2);
  if (qa)
    await page.screenshot({
      path: qa + (old ? "/before.png" : "/after.png"),
      animations: "disabled",
    });
  if (old) return;
  await expect(page.locator("main")).toContainText("线材 2 条");
  await expect(page.locator(".toggle-group")).toContainText("2 条");
  const search = page.getByRole("searchbox");
  await search.fill("AMS Lite 1");
  await expect(cards).toHaveCount(1);
  await expect(cards).toContainText("32%");
  await search.fill("Studio-West");
  await expect(cards).toHaveCount(1);
  await search.fill("");
  await cards.filter({ hasText: "32%" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.locator("summary").filter({ hasText: "识别记录" }).click();
  await expect(dialog).toContainText("识别记录");
  await expect(dialog).toContainText("AMS Lite 1");
  await expect(dialog).toContainText("AMS 4");
  if (qa)
    await page.screenshot({ path: qa + "/detail.png", animations: "disabled" });
  await dialog.getByLabel("每卷价格（元）").fill("65");
  await dialog.getByRole("button", { name: "保存", exact: true }).click();
  await expect.poll(() => saves).toEqual([common.id]);
  await page.keyboard.press("Escape");
  await cards.filter({ hasText: "52%" }).click();
  await dialog.getByLabel("每卷价格（元）").fill("76");
  await dialog.getByRole("button", { name: "保存", exact: true }).click();
  await expect.poll(() => saves).toEqual([common.id, other.id]);
  await page.keyboard.press("Escape");
  const refresh = async () => {
    const done = page.waitForResponse("**" + root + "/api/v1/materials");
    await page.getByLabel("刷新耗材").click();
    await done;
  };
  offline = true;
  common.lastSeen = now + 1;
  common.remainingAt = now + 1;
  common.remaining = 14;
  await refresh();
  await expect(cards.filter({ hasText: "14%" })).toHaveCount(1);
  offline = false;
  remote.lastSeen = now + 2;
  remote.remaining = 101;
  remote.remainingAt = now + 2;
  await refresh();
  await expect(cards.filter({ hasText: "14%" })).toHaveCount(1);
  remote.remaining = 7;
  await refresh();
  await expect(cards.filter({ hasText: "7%" })).toHaveCount(1);
  await expect(cards).toHaveCount(2);
});
