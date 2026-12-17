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
  await expect(page.locator(".printer-head")).toContainText("主机离线");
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

test("materials with duplicate identifiers keep their host name in the combined inventory", async ({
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
        items: [{ ...item, nodeId: r.request().url().includes(root) ? node : "a".repeat(32) }],
        ribbons: [],
      },
    }),
  );
  await page.goto("/#materials");
  await expect(page.locator("button.supply")).toHaveCount(2);
  await page.getByRole("searchbox").fill("Studio-West");
  await expect(page.locator("button.supply")).toHaveCount(1);
  await page.locator("button.supply").click();
  await expect(page.getByRole("dialog")).toContainText(peer.name);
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
    "makera-cnc",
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
  await page.getByRole("button", { name: /192\.168\.7\.43/ }).click();
  await expect(picker).toHaveValue("makera-cnc");
  await expect(page.getByLabel("设备名称", { exact: true })).toHaveValue(
    "工作台",
  );
  await expect(page.getByLabel("IP 地址", { exact: true })).toHaveValue(
    "192.168.7.43",
  );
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

test("a shared workspace routes photo and CNC cards without any remote 3D printers", async ({
  page,
}) => {
  const { data, requests } = await lab(page, "paired");
  const source = await (await page.request.get("/api/v1/overview")).json();
  data.devices = source.devices
    .filter((d: { kind: string }) => ["photo", "cnc"].includes(d.kind))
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
  await expect(cards).toHaveCount(2);
  await expect(page.locator(".summary")).toContainText(/2\s*工作中/);
  await expect(cards.locator(".host")).toHaveText([peer.name, peer.name]);
  await expect(page.locator(".entry-host").first()).toHaveCSS(
    "background-color",
    "rgba(0, 0, 0, 0)",
  );
  await cards.filter({ hasText: "Makera" }).click();
  await expect(page.locator("main h1")).toContainText(
    "Makera CNC · Studio-West",
  );
  await expect(page.getByRole("button", { name: "新建任务" })).toHaveCount(0);
  await page.goto("/");
  await cards.filter({ hasText: "Princiao" }).click();
  await expect(page.locator("main h1")).toContainText(
    "Princiao Smart 2 Pro · Studio-West",
  );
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
        state.reason = "有待确认的开印操作";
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
  await expect(banner).toContainText("有待确认的开印操作，空闲后自动继续");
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
  const control = panel.getByRole("switch", { name: "空闲时自动更新" });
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
