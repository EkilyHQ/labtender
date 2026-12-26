import { test, expect, type Page } from "@playwright/test";
import { center, fixture } from "./computeFixture";
import { pictures } from "../src/live";

const gateway = "b".repeat(32);
const lab = "c".repeat(32);

async function prepare(page: Page) {
  await page.addInitScript(() => {
    const feeds: unknown[] = [];
    Object.assign(window, {
      feeds,
      EventSource: class extends EventTarget {
        closed = false;
        constructor(public url: string) {
          super();
          feeds.push(this);
        }
        close() {
          this.closed = true;
        }
      },
    });
  });
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: true } }),
  );
  const data = await (await page.request.get("/api/v1/overview")).json();
  data.demo = false;
  data.viewScope = "studio-1";
  data.viewPending = [];
  data.hostName = "我的 Mac";
  return data;
}
async function frame(page: Page, packet: object, index = -1) {
  await page.evaluate(
    ({ packet, index }) => {
      (window as any).feeds
        .at(index)
        .onmessage({ data: JSON.stringify(packet) });
    },
    { packet, index },
  );
}

test("sidebar follows live, paused and stale printers on every page without shifting old host deltas", async ({
  page,
}) => {
  const data = await prepare(page);
  const stamp = Math.floor(data.timestamp);
  await page.clock.setFixedTime(new Date(stamp * 1000));
  const [a1, x2d, photo] = data.devices;
  Object.assign(a1, { state: "IDLE", online: true, errors: [], progress: null, minutes: null });
  Object.assign(x2d, {
    state: "RUNNING", online: true, progress: 62, minutes: 78, updated: stamp, errors: [],
  });
  const legacy = {
    id: "mill", kind: "cnc", templateId: "makera-cnc", name: "旧机床", state: "Run",
    errors: ["旧警告"], online: true, updated: stamp,
  };
  data.devices = [a1, legacy, x2d, photo];
  data.demo = true;
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.goto("/");
  const sidebar = page.locator("#navigation");
  const nav = (name: string) => sidebar.getByRole("button", { name, exact: true }).click();
  const printers = sidebar.locator("#list-3d .entry");
  const row = printers.nth(1);
  await expect(printers).toHaveCount(2);
  await frame(page, { seq: 0, full: data });
  let seq = 0;
  const change = (index: number, values: object) =>
    frame(page, {
      seq: ++seq,
      changes: { timestamp: data.timestamp + seq },
      removed: [],
      rows: [[index, values, []]],
    });
  await change(1, { state: "STOPPED", errors: ["旧故障"] });
  await change(2, { progress: 63, minutes: 75 });
  for (const name of ["文件", "耗材库", "聊天", "设置", "总览", "3D 打印机总览"]) {
    await nav(name);
    await expect(printers.first().locator(".entry-state")).toHaveText("空闲");
    await expect(row.locator(".entry-device")).toHaveText(x2d.name);
    await expect(row.locator(".entry-state")).toHaveText("打印中 63%");
    await expect(row.locator(".entry-hint")).toHaveText("剩 1 小时 15 分");
    await expect(row.locator(".track")).toBeVisible();
    await expect(sidebar).not.toContainText(/旧机床|旧故障|中转|主机|重连|同步/);
  }
  await nav("聊天");
  await change(2, { state: "PAUSE", pauseReason: "manual", progress: 64 });
  await expect(row.locator(".entry-state")).toContainText(/暂停.*64%/);
  await expect(row.locator(".entry-hint")).toBeEmpty();
  await change(3, { state: "STOPPED", errors: ["检查相纸"], online: true, accepting: false });
  await expect(sidebar.locator("#list-photo .entry-state")).toContainText("已停止");
  await nav("文件");
  for (const status of [
    { online: true, state: "RUNNING", meshQuality: { age: 15 } },
    { online: false, state: "OFFLINE", meshOnline: false, connection: "stale" },
  ]) {
    await change(2, { ...status, updated: stamp - 73 });
    await expect(row.locator(".entry-state")).toHaveText("待更新");
    await expect(row.locator(".entry-hint")).toContainText("更新于");
    await expect(row.locator(".entry-hint")).not.toHaveAttribute("title");
    await expect(row.locator(".track")).toHaveCount(0);
    await expect(row).not.toContainText(/打印中|64%|剩/);
  }
  await nav("设置");
  await change(2, {
    online: true, state: "RUNNING", meshOnline: true, connection: "live",
    meshQuality: { age: 0 }, progress: 66, minutes: 0, updated: stamp,
  });
  await expect(row.locator(".entry-state")).toHaveText("打印中 66%");
  await expect(row.locator(".entry-hint")).toHaveText("剩不到 1 分钟");
  await page.evaluate(() => { location.hash = "type/cnc"; });
  await expect(page.locator(".empty-devices")).toContainText("该类型暂无设备");
  await expect(page.locator("main .device-card")).toHaveCount(0);
  await nav("总览");
  await frame(page, {
    seq: ++seq, full: { ...data, timestamp: data.timestamp + seq, devices: [legacy] },
  });
  await expect(page.locator(".empty-devices")).toContainText("还没有配置设备");
  await expect(sidebar.locator(".entry")).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText("旧机床");
});

test("a missing delta triggers a full read, retired streams and duplicates cannot restore controls", async ({
  page,
}) => {
  await page.clock.install();
  const data = await prepare(page);
  let reads = 0;
  const writes: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST") writes.push(r.url());
  });
  await page.route("**/api/v1/overview", (r) => {
    reads++;
    return r.fulfill({ json: data });
  });
  await page.goto("/#a1");
  await expect
    .poll(() => page.evaluate(() => (window as any).feeds?.[0]?.url))
    .toBe("/api/v1/events?delta=1");
  const stamp = data.timestamp;
  await frame(page, { seq: 0, full: data });
  const name = page.locator(".printer-head h1");
  await expect(name).toHaveText(data.devices[0].name);
  await frame(page, {
    seq: 1,
    changes: { timestamp: stamp + 1 },
    removed: [],
    rows: [[0, { name: "已更新" }, []]],
  });
  await expect(name).toHaveText("已更新");
  data.timestamp = stamp + 4;
  data.devices[0].name = "重新读取";
  const prior = reads;
  await frame(page, {
    seq: 3,
    changes: { timestamp: stamp + 3 },
    removed: [],
    rows: [[0, { name: "缺帧" }, []]],
  });
  await expect(name).toHaveText("重新读取");
  expect(reads).toBe(prior + 1);
  expect(await page.evaluate(() => (window as any).feeds[0].closed)).toBe(true);
  await frame(
    page,
    { seq: 4, full: { ...data, timestamp: stamp + 90, devices: [] } },
    0,
  );
  await page.clock.fastForward(7000);
  await frame(page, { seq: 0, full: data });
  await page.clock.fastForward(9000);
  await expect(page.locator(".printer-head")).toContainText("更新于");
  await expect(page.getByText(/看板正在重连.*上次同步/)).toHaveCount(0);
  await expect(page.locator(".camera video:visible,.task-line")).toHaveCount(0);
  await expect(name).toHaveText("重新读取");
  await frame(page, { seq: 0, full: { ...data, timestamp: stamp + 18 } });
  await expect(page.getByText(/看板正在重连.*上次同步/)).toHaveCount(0);
  await expect(page.locator(".task-line")).toBeVisible();
  expect(writes).toEqual([]);
});

test("the last fresh sample expires between polling ticks and cannot refresh itself", async ({page}) => {
  await page.clock.install({ time: new Date("2026-06-01T16:00:00Z") });
  await page.clock.pauseAt(new Date("2026-06-01T16:01:00Z"));
  const data = await prepare(page);
  await page.route("**/api/v1/overview", r => r.fulfill({json: data}));
  await page.goto("/#a1");
  await page.clock.runFor(175);
  await frame(page, {seq:0,full:data});
  await expect(page.locator(".task-line")).toBeVisible();
  await page.clock.runFor(11999);
  await expect(page.locator(".task-line")).toBeVisible();
  await page.clock.runFor(1);
  await expect(page.locator(".task-line")).toHaveCount(0);
  await frame(page, {seq:1,full:data});
  await expect(page.locator(".printer-head")).toContainText("更新于");
  await frame(page, {seq:2,full:{...data,timestamp:data.timestamp+12}});
  await expect(page.locator(".task-line")).toBeVisible();
});

test("an ordered but buffered frame cannot reopen a stale dashboard", async ({
  page,
}) => {
  await page.clock.install();
  const data = await prepare(page);
  // The host clock is five minutes behind this browser.
  data.timestamp = Date.now() / 1000 - 300;
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.goto("/#a1");
  await frame(page, { seq: 0, full: data });
  await expect(page.locator(".task-line")).toBeVisible();
  await page.clock.fastForward(15000);
  await expect(page.locator(".printer-head")).toContainText("更新于");
  await expect(page.getByText(/看板正在重连.*上次同步/)).toHaveCount(0);
  await frame(page, {
    seq: 0,
    full: { ...data, timestamp: data.timestamp + 1 },
  });
  await expect(page.locator(".task-line")).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).feeds.at(-1).closed)).toBe(
    true,
  );
  data.timestamp += 16;
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await frame(page, { seq: 0, full: data });
  await expect(page.locator(".task-line")).toBeVisible();
});

const clockTime = Date.parse("2026-06-01T16:01:00Z");
async function clockFixture(page: Page) {
  await page.clock.install({ time: new Date(clockTime - 60000) });
  await page.clock.pauseAt(new Date(clockTime));
  const data = await prepare(page);
  data.timestamp = clockTime / 1000 - 300;
  Object.assign(data.devices[0], {
    online: true, state: "RUNNING", progress: 68, minutes: 42, updated: data.timestamp,
  });
  return data;
}
async function startClock(page: Page, data: object) {
  await page.goto("/#a1");
  await frame(page, { seq: 0, full: data });
  await expect(page.locator(".task-line")).toBeVisible();
}
async function clockRead(page: Page, advance: number) {
  const response = page.waitForResponse("**/api/v1/overview");
  await page.clock.fastForward(advance);
  await (await response).finished();
  await page.evaluate(() => Promise.resolve());
}
async function clockCapture(page: Page, name: string, live: boolean) {
  const dir = process.env.LABTENDER_CLOCK_QA;
  const before = dir && process.env.LABTENDER_CLOCK_BASELINE === "1";
  if (before ? !live : live) await expect(page.locator(".task-line")).toBeVisible();
  else {
    await expect(page.locator(".printer-head")).toContainText("更新于");
    await expect(page.locator(".task-line")).toHaveCount(0);
  }
  if (dir) await page.screenshot({ path: dir + "/" + name + ".png", animations: "disabled" });
}

test("clock skew: a frame buffered exactly 12 seconds cannot restore live controls", async ({ page }) => {
  const data = await clockFixture(page);
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await startClock(page, data);
  await clockRead(page, 14000);
  await expect(page.locator(".task-line")).toHaveCount(0);
  await frame(page, { seq: 1, full: { ...data, timestamp: data.timestamp + 2 } });
  await clockCapture(page, "buffered", false);
});

test("clock skew: independent advancing reads confirm a server clock rollback", async ({ page }) => {
  const data = await clockFixture(page);
  const stamp = data.timestamp;
  await page.route("**/api/v1/overview", (r) =>
    r.fulfill({ json: data, headers: { "X-Lab-Sample-Age": "0.2" } }),
  );
  await startClock(page, data);
  data.timestamp = data.devices[0].updated = stamp - 287;
  await clockRead(page, 13000);
  await expect(page.locator(".task-line")).toHaveCount(0);
  await clockRead(page, 2000); // The same read twice is still one observation.
  await expect(page.locator(".task-line")).toHaveCount(0);
  data.timestamp = data.devices[0].updated = stamp - 281;
  await clockRead(page, 4000);
  await clockCapture(page, "recovered", true);
  await frame(page, { seq: 1, full: { ...data, timestamp: stamp + 1, devices: [] } }, 0);
  await expect(page.locator(".printer-head h1")).toHaveText(data.devices[0].name);
});

test("an 11-second backlog has only one second left, even with duplicate corrections", async ({ page }) => {
  const data = await clockFixture(page);
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await startClock(page, data);
  await clockRead(page, 13000);
  const next = { ...data, timestamp: data.timestamp + 2 };
  await frame(page, { seq: 1, full: next });
  await page.clock.runFor(999);
  await frame(page, { seq: 2, full: next });
  await expect(page.locator(".task-line")).toBeVisible();
  await page.clock.runFor(1);
  await expect(page.locator(".task-line")).toHaveCount(0);
});

test("a browser clock rollback cannot postpone fallback or reconnection", async ({ page }) => {
  const data = await clockFixture(page);
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await startClock(page, data);
  await page.clock.setSystemTime(new Date(clockTime - 300000));
  data.timestamp += 16;
  data.devices[0].name = "重新读取";
  await clockRead(page, 16000);
  await expect(page.locator(".printer-head h1")).toHaveText("重新读取");
  await expect(page.locator(".task-line")).toBeVisible();
  expect(await page.evaluate(() => (window as any).feeds[0].closed)).toBe(true);
});

test("the age of a read includes time spent in transit", async ({ page }) => {
  const data = await clockFixture(page);
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/v1/overview", async (r) => {
    await gate;
    await r.fulfill({
      json: { ...data, timestamp: data.timestamp + 6 },
      headers: { "X-Lab-Sample-Age": "6.5" },
    });
  });
  await startClock(page, data);
  const request = page.waitForRequest("**/api/v1/overview");
  const response = page.waitForResponse("**/api/v1/overview");
  try {
    await page.clock.fastForward(6500);
    await request;
    await page.clock.fastForward(5500);
  } finally {
    release();
  }
  await (await response).finished();
  await page.clock.runFor(200);
  await expect(page.locator(".task-line")).toHaveCount(0);
  await expect(page.locator(".printer-head")).toContainText("更新于");
});

test("slow reads cannot overwrite a newer stream, but a real revocation still applies", async ({ page }) => {
  const data = await clockFixture(page);
  await startClock(page, data);
  for (const seq of [1, 2]) {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => { release = resolve; });
    await page.route("**/api/v1/overview", async (r) => {
      await gate;
      if (seq === 2) await r.fulfill({ status: 403 });
      else await r.fulfill({ json: { ...data, timestamp: data.timestamp + 300, devices: [] } });
    }, { times: 1 });
    const request = page.waitForRequest("**/api/v1/overview");
    const response = page.waitForResponse("**/api/v1/overview");
    try {
      await page.clock.fastForward(6500);
      await request;
      await frame(page, { seq, full: { ...data, timestamp: data.timestamp + 6.5 * seq } });
    } finally {
      release();
    }
    const reply = await response;
    expect(reply.status()).toBe(seq === 1 ? 200 : 403);
    if (seq === 1) {
      await reply.finished();
      await page.clock.runFor(50);
      await expect(page.locator(".task-line")).toBeVisible();
    }
  }
  await expect(page.getByText("访问权限已失效，请重新授权。")).toBeVisible();
  await expect(page.locator(".task-line")).toHaveCount(0);
});

test("stream setup counts once on first connection and on reconnect", async ({ page }) => {
  const data = await clockFixture(page);
  await page.route("**/api/v1/overview", (r) => r.fulfill({ status: 503 }));
  await page.goto("/#a1");
  const sample = (seq: number, offset: number, age: number) =>
    frame(page, { seq, full: { ...data, timestamp: data.timestamp + offset, sampleAge: age } });
  const live = page.locator(".task-line");
  const closed = () => page.evaluate(() => (window as any).feeds.at(-1).closed);
  await page.clock.runFor(2000);
  await sample(0, 0, 10);
  expect(await closed()).toBe(true);
  await expect(live).toHaveCount(0);
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await sample(0, 2, 0);
  await expect(live).toBeVisible();
  for (let seq = 1; seq <= 4; seq++) {
    await page.clock.runFor(4000);
    await sample(seq, 2 + 4 * seq, 0);
    expect(await closed()).toBe(false);
    await expect(live).toBeVisible();
  }
  await page.clock.fastForward(13000);
  await expect(live).toHaveCount(0);
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await page.clock.runFor(2000);
  await sample(0, 33, 10);
  expect(await closed()).toBe(true);
  await expect(live).toHaveCount(0);
});

test("restoring a suspended page rechecks age even when the monotonic clock paused", async ({ page }) => {
  const data = await clockFixture(page);
  await page.route("**/api/v1/overview", (r) =>
    r.fulfill({ json: { ...data, timestamp: data.timestamp + 15 }, headers: { "X-Lab-Sample-Age": "-1" } }),
  );
  await startClock(page, data);
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide")));
  await page.clock.setSystemTime(new Date(clockTime + 15000));
  const response = page.waitForResponse("**/api/v1/overview");
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
  await (await response).finished();
  await expect(page.locator(".task-line")).toHaveCount(0);
  await expect(page.locator(".printer-head")).toContainText("更新于");
  await frame(page, { seq: 0, full: { ...data, timestamp: data.timestamp + 15, sampleAge: 0 } });
  await expect(page.locator(".task-line")).toBeVisible();
});

test("a fast directory appears while the slow peer is pending, completion is driven by status", async ({
  page,
}) => {
  const data = await prepare(page);
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  const items = ["本机底座", "工作台支架", "异地旋钮"].map((name, i) => ({
    sha256: "abc"[i].repeat(64),
    size: 1048576,
    uses: [
      {
        kind: "archive",
        record: 40 + i,
        open: false,
        plate: 1,
        device: "a1",
        printer: "Bambu Lab A1",
        at: 1797500000,
        filename: name + ".gcode.3mf",
        task: name,
      },
    ],
  }));
  const modes: string[] = [];
  let complete = false;
  await page.route("**/api/v1/files", (r) => {
    const mode = r.request().headers()["x-lab-view"];
    modes.push(mode);
    const pending = complete
      ? []
      : mode === "first"
        ? ["fast", "slow"]
        : ["slow"];
    return r.fulfill({
      json: {
        items: items.slice(0, 3 - pending.length),
        partial: !!pending.length,
        sync: { pending, refreshing: pending.length },
      },
      headers: complete ? {} : { "X-Lab-Refreshing": "1" },
    });
  });
  await page.route("**/cover", (r) => r.abort());
  await page.goto("/");
  await frame(page, { seq: 0, full: data });
  await expect(page.locator(".overview h1")).toBeVisible();
  await page.evaluate(() => {
    location.hash = "files";
  });
  const tiles = page.locator(".file-grid .file");
  await expect(tiles).toHaveCount(2);
  await expect(tiles.last()).toBeEnabled();
  await expect(tiles.last()).toContainText("工作台支架");
  await frame(page, {
    seq: 1,
    changes: { timestamp: data.timestamp + 1, viewPending: ["slow"] },
    removed: [],
  });
  await page.getByRole("searchbox").fill("工作台");
  await expect(tiles).toHaveCount(1);
  expect(modes).toEqual(["first", "progress"]);
  complete = true;
  await page.evaluate(() =>
    (window as any).feeds
      .at(-1)
      .dispatchEvent(new MessageEvent("views", { data: "[]" })),
  );
  await expect.poll(() => modes).toEqual(["first", "progress", "progress"]);
  await expect(tiles).toHaveCount(1);
  await page.getByRole("searchbox").clear();
  await expect(tiles).toHaveCount(3);
});

test("a file retry includes links discovered since the first attempt", async ({
  page,
}) => {
  const data = await prepare(page);
  data.sharedNodes = [{ nodeId: lab, name: "实验室" }];
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/cover", (r) => r.abort());
  let reads = 0;
  await page.route("**/api/v1/files", async (r) => {
    if (++reads === 1) {
      await frame(page, { seq: 0, full: data });
      await expect(page.locator(".device-heading")).toBeAttached();
      return r.fulfill({ status: 502 });
    }
    return r.fulfill({ json: { items: [sharedArchive("a1", 0)] } });
  });
  await page.goto("/#files");
  await expect(page.locator(".file-grid .file")).toHaveCount(1);
  await expect(page.getByRole("searchbox")).toBeEnabled();
  expect(reads).toBe(2);
  // A link learned after the successful request still requires a read.
  await frame(page, {
    seq: 1,
    changes: { timestamp: data.timestamp + 1, sharedNodes: [] },
    removed: [],
  });
  await expect.poll(() => reads).toBe(3);
});

test("offline inventories skip only confirmed misses and resume on reconnect", async ({
  page,
}) => {
  const data = await prepare(page);
  const now = data.timestamp;
  const backup = { nodeId: gateway, name: "备用连接", snapshotAt: now - 80 };
  const source = { nodeId: lab, name: "实验室", snapshotAt: now - 80 };
  data.sharedNodes = [];
  data.snapshotNodes = [source, { ...backup, missingViews: ["materials"] }];
  let attempts = 0;
  let lost = false;
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/api/v1/materials", (r) => {
    const url = r.request().url();
    const first = url.includes(lab);
    const second = url.includes(gateway);
    if (second) attempts++;
    if (second && lost)
      return r.fulfill({ status: 204, headers: { "X-Lab-View-Missing": "1" } });
    const nodeId = first ? lab : second ? gateway : "a".repeat(32);
    const item = {
      id: (first ? "1" : "2").repeat(24),
      name: "PLA Basic", type: "PLA", color: "FF9016", identified: true,
      remainingSupported: true, loaded: true, model: "A1", firstSeen: now - 900,
      lastSeen: now - 80, remaining: first ? 70 : 55, remainingAt: now - 80,
      device: "A1", slot: "AMS Lite 1",
    };
    return r.fulfill({
      headers: first ? { "X-Lab-Snapshot": String(now - 80) } : {},
      json: { nodeId, items: first || second ? [item] : [], ribbons: [] },
    });
  });
  await page.goto("/#materials");
  await frame(page, { seq: 0, full: data });
  const cards = page.locator(".supply");
  await expect(cards).toContainText(["70%"]);
  expect(attempts).toBe(0);
  await frame(page, {
    seq: 1,
    changes: { sharedNodes: [backup], snapshotNodes: [source] },
    removed: [],
  });
  await expect(cards).toHaveCount(2);
  expect(attempts).toBeGreaterThan(0);
  lost = true;
  const missing = page.waitForResponse((r) => r.url().includes(gateway) && r.status() === 204);
  const refresh = page.getByLabel("刷新耗材");
  await refresh.click();
  await missing;
  await expect(refresh).toBeEnabled();
  await expect(cards).toHaveCount(2);
  await expect(cards.filter({ hasText: "55%" })).toHaveCount(1);
  const online = attempts;
  await frame(page, { seq: 2, full: data });
  await page.evaluate(() => { location.hash = ""; });
  await expect(page.locator(".overview h1")).toBeVisible();
  await page.evaluate(() => { location.hash = "materials"; });
  await expect(cards).toHaveCount(2);
  expect(attempts).toBe(online);
  await frame(page, {
    seq: 3,
    full: { ...data, snapshotNodes: [source], viewScope: "studio-2", timestamp: now + 1 },
  });
  await expect(cards).toHaveCount(1);
  await expect(cards).toContainText(["70%"]);
});

test("a retained timeline opens a read-only task without its owner, then drops it on revocation", async ({
  page,
}) => {
  const data = await prepare(page);
  const printer = data.devices[0];
  const now = data.timestamp;
  data.sharedNodes = [];
  data.snapshotNodes = [
    { nodeId: lab, name: "树莓派 3", snapshotAt: now - 200 },
  ];
  data.devices = [
    {
      ...printer,
      id: "@" + lab + ":a1",
      meshNode: lab,
      meshHost: "树莓派 3",
      meshQuality: { age: 200, delay: 0, gaps: 0 },
      meshOnline: false,
      online: false,
      panels: [],
      state: "OFFLINE",
      task: null,
      canReprint: false,
      printQueue: null,
    },
  ];
  let denied = false;
  const details: string[] = [];
  page.on("request", (r) => {
    if (r.url().includes("print-history/") || r.url().includes("/reprint"))
      details.push(r.url());
  });
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/api/v1/print-timeline?days=7", (r) =>
    r.fulfill({ json: { items: [] } }),
  );
  await page.route("**/manage/mesh/peer/**", (r) => {
    if (!r.request().url().includes("print-timeline"))
      return r.fulfill({ json: { nodeId: lab, items: [] } });
    if (denied)
      return r.fulfill({ status: 403, headers: { "X-Lab-View-Denied": "1" } });
    const row = {
      id: 12,
      device: "a1",
      first: now - 6500,
      seen: now - 3000,
      ended: now - 3000,
      state: "FINISH",
      task: "实验量杯",
      open: false,
    };
    return r.fulfill({
      headers: { "X-Lab-Snapshot": String(now - 200) },
      json: {
        nodeId: lab,
        items: [row, { ...row, id: 13, task: "过时的活动任务", open: true }],
      },
    });
  });
  await page.goto("/");
  await frame(page, { seq: 0, full: data });
  const bar = page.locator(".gantt .bar");
  await expect(bar).toHaveCount(1);
  await bar.click();
  const detail = page.getByRole("dialog", { name: /历史任务详情/ });
  await expect(detail).toContainText("实验量杯");
  await expect(detail).toContainText("已完成");
  await expect(detail.locator("button")).toHaveCount(1);
  await expect(detail.locator("a,input")).toHaveCount(0);
  expect(details).toEqual([]);
  denied = true;
  data.timestamp++;
  data.devices[0].lastState = "IDLE";
  data.devices[0].state = "UNKNOWN";
  await frame(page, { seq: 0, full: data });
  await expect(detail).toHaveCount(0);
  await expect(bar).toHaveCount(0);
  expect(details).toEqual([]);
});

function sharedArchive(device: string, index: number) {
  return {
    sha256: "abc"[index].repeat(64),
    size: 2048,
    cachedOriginal: true,
    uses: [
      {
        kind: "archive",
        record: 41 + index,
        open: false,
        plate: 1,
        device,
        printer: "Bambu Lab A1",
        task: "样品" + index,
        at: 1797500000,
        filename: "sample" + index + ".gcode.3mf",
      },
    ],
  };
}

test("one physical printer has one file filter across failover, and a dispatch never changes target in place", async ({
  page,
}) => {
  const data = await prepare(page);
  const local = data.devices[0],
    remote = "@" + lab + ":a1";
  const links = (first: boolean) => {
    const ids = ["a1", remote];
    const connections = ids.map((id, i) => ({
      id,
      local: !i,
      host: i ? "树莓派 3" : "Mac",
      waiting: 0,
      online: i > 0 || first,
    }));
    data.devices = ids.map((id, i) => ({
      ...local,
      id,
      connections,
      model: "A1",
      online: connections[i].online,
      panels: [],
      canReprint: connections[i].online,
      alternateOf: i === Number(!first) ? undefined : ids[Number(!first)],
      ...(i
        ? {
            nativeName: local.name,
            meshHost: "树莓派 3",
            meshOnline: true,
            meshNode: lab,
          }
        : {}),
    }));
    data.timestamp++;
  };
  links(true);
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/api/v1/files", (r) =>
    r.fulfill({
      json: {
        items: [
          sharedArchive("a1", 0),
          sharedArchive(remote, 1),
          sharedArchive("other", 2),
        ],
      },
    }),
  );
  await page.route("**/cover", (r) => r.abort());
  await page.goto("/#files");
  await frame(page, { seq: 0, full: data });
  const filter = page.getByLabel("筛选设备");
  const tiles = page.locator(".file-grid .file");
  await expect(tiles).toHaveCount(3);
  await expect(filter.locator("option")).toHaveCount(3);
  const key = await filter.locator("option").nth(1).getAttribute("value");
  await filter.selectOption(key!);
  await expect(tiles).toHaveCount(2);
  await tiles.first().click();
  const dialog = page.getByRole("dialog", { name: /文件详情/ });
  const target = dialog.getByLabel("目标打印机");
  await expect(target).toHaveValue("a1");
  links(false);
  await frame(page, { seq: 0, full: data });
  await expect(target).toHaveValue("");
  await expect(dialog.getByRole("button", { name: "新建任务" })).toBeDisabled();
  await target.selectOption(remote);
  await expect(dialog.getByRole("button", { name: "新建任务" })).toBeEnabled();
  await page.keyboard.press("Escape");
  await expect(filter).toHaveValue(key!);
  await expect(tiles).toHaveCount(2);
  await expect(page.locator(".entry-meta")).toHaveCount(1);
  await expect(page.locator(".entry-state")).toContainText("打印中");
  await expect(page.locator(".device-heading")).toHaveText("设备");
  await expect(page.locator("aside")).not.toContainText(/树莓派|中转|主机|重连/);
});

test("an original retries the first 502 quietly, displays delayed byte progress, and never replays a truncated body", async ({
  page,
}) => {
  const data = await prepare(page);
  await page.addInitScript(() => {
    const original = window.fetch;
    let attempts = 0;
    Object.assign(window, { downloads: () => attempts });
    window.fetch = async (input, init) => {
      if (
        !String(input).includes("/manage/files/library/") ||
        !String(input).endsWith("/download")
      )
        return original(input, init);
      attempts++;
      if (attempts === 1) return new Response("bad gateway", { status: 502 });
      if (attempts === 4) return new Response("forbidden", { status: 403 });
      if (attempts === 5) return new Response("missing", { status: 404 });
      if (attempts > 5) return new Response("gateway", { status: 502 });
      const body = new ReadableStream({
        start(sink) {
          sink.enqueue(new Uint8Array(1024));
          if (attempts === 3) {
            sink.close();
            return;
          }
          Object.assign(window, {
            complete: () => {
              sink.enqueue(new Uint8Array(1024));
              sink.close();
            },
          });
        },
      });
      return new Response(body, {
        headers: {
          "Content-Type": "application/octet-stream",
          "Content-Length": "2048",
        },
      });
    };
  });
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/api/v1/files", (r) =>
    r.fulfill({ json: { items: [sharedArchive("@" + lab + ":a1", 1)] } }),
  );
  await page.route("**/cover", (r) => r.abort());
  await page.goto("/#files");
  await frame(page, { seq: 0, full: data });
  await page.locator(".file-grid .file").click();
  const action = page.locator(".original-download");
  const download = action.getByRole("link");
  const progress = action.getByRole("status");
  await download.click();
  await expect(download).toHaveAttribute("aria-busy", "true");
  await expect(progress).toHaveCount(0);
  await expect(progress).toHaveText("1 KB / 2 KB");
  await expect(action).not.toContainText(/502|重试/);
  const file = page.waitForEvent("download");
  await page.evaluate(() => (window as any).complete());
  expect((await file).suggestedFilename()).toContain("sample1");
  await expect(progress).toHaveCount(0);
  const attempts = () => page.evaluate(() => (window as any).downloads());
  expect(await attempts()).toBe(2);
  await download.click();
  await expect(action.getByRole("alert")).toContainText("暂时无法读取完整原件");
  expect(await attempts()).toBe(3);
  await download.click();
  await expect(action.getByRole("alert")).toContainText("访问权限");
  await expect(action.locator("details")).not.toHaveAttribute("open", "");
  await action.locator("summary").click();
  await expect(action.locator("details")).toContainText("HTTP 403");
  expect(await attempts()).toBe(4);
  await download.click();
  await expect(action.getByRole("alert")).toContainText("暂时没有可读取的原件");
  await expect(action).not.toContainText(/移除|过期/);
  expect(await attempts()).toBe(5);
  await download.click();
  await expect(action.getByRole("alert")).toContainText("暂时无法读取完整原件");
  await expect(action.getByRole("alert")).not.toContainText(/502|gateway/);
  expect(await attempts()).toBe(7);
});

test("a remembered remote name stays inert without locking freshly confirmed local files", async ({
  page,
}) => {
  const data = await prepare(page);
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  const items = ["已核对原件", "等待远端"].map((task, i) => ({
    sha256: "ab"[i].repeat(64),
    size: 1048576,
    uses: [
      {
        kind: "archive",
        record: 41 + i,
        plate: 1,
        open: false,
        printer: "A1",
        device: i ? "@" + lab + ":a1" : "a1",
        at: 1797500000,
        filename: task + ".gcode.3mf",
        task,
      },
    ],
  }));
  const organization = { revision: 1, folders: [], placements: {} };
  let slow = false,
    release!: () => void;
  const hold = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/v1/files", async (r) => {
    if (slow && r.request().headers()["x-lab-view"] === "first")
      return r.fulfill({
        json: {
          items: items.slice(0, 1),
          organization,
          partial: true,
          sync: { refreshing: 1 },
        },
        headers: { "X-Lab-Refreshing": "1" },
      });
    if (slow) await hold;
    return r.fulfill({ json: { items, organization } });
  });
  await page.route("**/cover", (r) => r.abort());
  await page.goto("/");
  await frame(page, { seq: 0, full: data });
  await expect(page.locator(".overview h1")).toBeVisible();
  await page.evaluate(() => {
    location.hash = "files";
  });
  const tiles = page.locator(".file-grid .file");
  await expect(tiles).toHaveCount(2);
  await page.evaluate(() => {
    location.hash = "";
  });
  await expect(tiles).toHaveCount(0);
  slow = true;
  await page.evaluate(() => {
    location.hash = "files";
  });
  const previous = tiles.filter({ hasText: "等待远端" });
  try {
    await expect(previous).not.toContainText(/上次记录|等待同步/);
    await expect(previous).toHaveAttribute("draggable", "false");
    await previous.click();
    const preview = page.getByRole("dialog", { name: /文件详情/ });
    await expect(preview).toContainText("暂时无法读取原件");
    await expect(preview.locator("a[download]")).toHaveCount(0);
    await expect(preview.getByRole("button", { name: "新建任务" })).toHaveCount(
      0,
    );
    await page.keyboard.press("Escape");
    await tiles.filter({ hasText: "已核对原件" }).click();
    await expect(page.locator(".selected-items")).toContainText("移入回收站");
    await page.keyboard.press("Escape");
  } finally {
    release();
  }
  await expect(previous).toHaveAttribute("draggable", "true");
  await expect(previous).not.toContainText("上次记录");
});

test("membership refresh keeps only studio titles and search within the same local grant", async ({ page }) => {
  const data = await prepare(page);
  data.studioTasks = true;
  data.libraryScope = "scope-a";
  let block!: () => void;
  const slow = new Promise<void>((resolve) => { block = resolve; });
  let hold = false;
  let reads = 0;
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/api/v1/files", async (r) => {
    ++reads;
    const scope = data.libraryScope;
    if (hold) await slow;
    await r.fulfill({ json: {
      libraryScope: scope,
      studioTitles: {
        ["a".repeat(64)]: "plate-studio.gcode.3mf",
        ["c".repeat(64)]: "plate-recycled.gcode.3mf",
        ["d".repeat(64)]: "plate-hidden.gcode.3mf",
      },
      items: ["plate-studio", "plate-private", "plate-recycled", "plate-hidden"].map((name, n) => ({
        sha256: "abcd"[n].repeat(64), size: 200,
        studioTitle: "plate-forged.gcode.3mf",
        uses: [{ kind: "cached", plate: 3, device: "source", printer: "A1",
          filename: name + ".gcode.3mf", at: 1797500000 }],
      })),
      organization: {
        revision: 1,
        folders: [{ id: 1, parent: 0, name: "已移除" }, { id: 2, parent: 1, name: "子目录" }],
        placements: { ["d".repeat(64)]: 2 },
        trash: { ["c".repeat(64)]: 1 },
        hidden: { 1: 1 },
      },
    } });
  });
  await page.goto("/");
  await frame(page, { seq: 0, full: data });
  await page.locator("#navigation").getByRole("button", {name: "文件", exact: true}).click();
  const search = page.getByRole("searchbox");
  const tiles = page.locator(".file-grid .file");
  await expect(tiles).toHaveCount(2);
  await search.fill("plate");
  const before = reads;
  hold = true;
  try {
    data.viewScope = "studio-2";
    await frame(page, { seq: 21, full: { ...data, timestamp: data.timestamp + 1 } });
    await expect.poll(() => reads).toBeGreaterThan(before);
    await expect(search).toHaveValue("plate");
    await expect(tiles).toHaveCount(1);
    await expect(tiles).toContainText("plate-studio");
    await expect(tiles).toHaveAttribute("draggable", "false");
    await expect(tiles).toBeDisabled();
    await expect(tiles).not.toContainText(/盘|主机|private|forged|recycled|hidden/);
    await expect(tiles.locator("img, a, [href], [src]")).toHaveCount(0);
    await tiles.dispatchEvent("dblclick");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    data.libraryScope = "scope-b";
    await frame(page, { seq: 22, full: { ...data, timestamp: data.timestamp + 2 } });
    await expect(search).toHaveValue("");
    await expect(tiles).toHaveCount(0);
  } finally {
    block();
  }
});

test("an early studio list waits for the matching grant and forgets it on denial", async ({ page }) => {
  const data = await prepare(page);
  data.studioTasks = true;
  data.libraryScope = "scope-a";
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  let deny = false;
  let mismatch = false;
  const sha = "a".repeat(64);
  await page.route("**/api/v1/access", async (route) => {
    await gate;
    await route.fulfill({ json: { manage: true } });
  });
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/api/v1/files", (r) => deny
    ? r.fulfill({ status: 403 })
    : r.fulfill({ json: {
        libraryScope: mismatch ? "scope-b" : data.libraryScope,
        studioTitles: { [sha]: "plate-early.gcode.3mf" },
        items: [{ sha256: sha, size: 200, uses: [{ kind: "cached", plate: 3, device: "source",
          printer: "A1", filename: "plate-early.gcode.3mf", at: 1797500000 }] }],
        organization: { revision: 1, folders: [], placements: {} },
      } }));
  const response = page.waitForResponse("**/api/v1/files");
  await page.goto("/#files");
  const search = page.getByRole("searchbox");
  const tiles = page.locator(".file-grid .file");
  try {
    await frame(page, { seq: 0, full: data });
    await (await response).finished();
    await search.fill("plate");
    await expect(tiles).toHaveCount(0);
  } finally {
    release();
  }
  await expect(tiles).toBeEnabled();
  await expect(tiles).toContainText("plate-early");
  deny = true;
  await page.getByRole("button", { name: "刷新文件" }).click();
  await expect(tiles).toHaveCount(0);
  await expect(search).toHaveValue("");
  deny = false;
  mismatch = true;
  await search.fill("plate");
  await page.getByRole("button", { name: "刷新文件" }).click();
  await expect(search).toHaveValue("");
  await expect(tiles).toHaveCount(0);
  mismatch = false;
  await page.getByRole("button", { name: "刷新文件" }).click();
  await expect(tiles).toBeEnabled();
  await search.fill("plate");
  const nav = page.locator("#navigation");
  await nav.getByRole("button", { name: "总览", exact: true }).click();
  await expect(search).toHaveCount(0);
  await nav.getByRole("button", { name: "文件", exact: true }).click();
  await expect(search).toHaveValue("");
  await expect(tiles).toBeEnabled();
  await search.fill("plate");
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide")));
  await expect(tiles).toHaveCount(0);
  await expect(search).toHaveValue("");
});

test("the file list can arrive before permissions without changing the first click", async ({
  page,
}) => {
  const data = await prepare(page);
  let release!: () => void;
  const hold = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/v1/overview", async (r) => {
    await hold;
    await r.fulfill({ json: data });
  });
  await page.route("**/api/v1/files", (r) =>
    r.fulfill({
      json: {
        items: [
          {
            sha256: "a".repeat(64),
            size: 1024,
            uses: [
              {
                kind: "archive",
                record: 42,
                open: false,
                plate: 1,
                device: "a1",
                printer: "A1",
                at: 1797500000,
                filename: "支架.gcode.3mf",
                task: "支架",
              },
            ],
          },
        ],
        organization: { revision: 1, folders: [], placements: {} },
      },
    }),
  );
  await page.goto("/#files");
  const tile = page.locator(".file-grid .file");
  try {
    await expect(tile).toBeVisible();
    await expect(tile).toBeDisabled();
  } finally {
    release();
  }
  await expect(tile).toBeEnabled();
  await tile.click();
  await expect(page.locator(".selected-items")).toContainText("移入回收站");
});

test("a direct link to an offline path opens the physical printer over an available relay", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const data = await prepare(page);
  data.sharedNodes = [
    { nodeId: gateway, name: "工作台" },
    { nodeId: lab, name: "树莓派", via: gateway },
  ];
  data.snapshotNodes = [
    {
      nodeId: "d".repeat(32),
      name: "异地节点",
      snapshotAt: data.timestamp - 70,
    },
  ];
  const id = "@" + lab + ":a1";
  const connections = [
    { id: "a1", host: "本机", local: true, online: false, waiting: null },
    { id, host: "树莓派", local: false, online: true, waiting: 2 },
  ];
  const printer = data.devices[0];
  data.devices = [
    {
      ...printer,
      connections,
      online: false,
      alternateOf: id,
      state: "OFFLINE",
      panels: [],
      connection: "offline",
    },
    {
      ...printer,
      connections,
      id,
      meshNode: lab,
      meshHost: "树莓派",
      meshVia: gateway,
      meshOnline: true,
      panels: [],
      name: "A1 · 树莓派",
      nativeName: "A1",
    },
  ];
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/manage/mesh/peer/**", (r) =>
    r.fulfill({ json: { nodeId: lab, items: [] } }),
  );
  await page.goto("/");
  await frame(page, { seq: 0, full: data });
  await expect(page.locator("button.device")).toHaveCount(1);
  await expect(
    page.getByRole("button", { name: /工作室同步详情/ }),
  ).toHaveCount(0);
  await expect(page.locator(".overview")).not.toContainText(
    /工作台|树莓派|异地节点|中转/,
  );
  await page.evaluate(() => {
    location.hash = "a1";
  });
  await expect(page.locator(".printer-head")).not.toContainText(/树莓派|中转/);
  await expect(page.getByText("切换队列")).toHaveCount(0);
  await expect(page.locator(".printer-head h1")).toHaveText("A1");
  expect(decodeURIComponent(new URL(page.url()).hash)).toBe("#" + id);
  await expect(page.getByRole("button", { name: /设备同步详情/ })).toHaveCount(
    0,
  );
  expect(
    await page.evaluate(() => document.body.scrollWidth <= innerWidth),
  ).toBeTruthy();
});

test("overview follows one physical printer across repeated changes without issuing a command", async ({
  page,
}) => {
  const data = await prepare(page);
  const original = data.devices[0],
    remote = "@" + lab + ":a1";
  data.sharedNodes = [{ nodeId: lab, name: "Pi 3" }];
  const writes: string[] = [];
  page.on("request", (r) => {
    // The bed-photo list uses a read-only POST. Any other POST could be a command.
    if (
      r.method() !== "GET" &&
      !(
        r.method() === "POST" &&
        new URL(r.url()).pathname === "/manage/bed/list"
      )
    )
      writes.push(r.url());
  });
  function update(isLocal: boolean) {
    data.timestamp++;
    const connections = [
      {
        id: original.id,
        local: true,
        host: "Mac",
        online: isLocal,
        waiting: 0,
      },
      { id: remote, local: false, host: "Pi 3", online: true, waiting: 0 },
    ];
    data.devices = [
      {
        ...original,
        online: isLocal,
        panels: [],
        state: isLocal ? "IDLE" : "OFFLINE",
        alternateOf: isLocal ? undefined : remote,
        connections,
      },
      {
        ...original,
        id: remote,
        name: original.name + " · Pi 3",
        nativeName: original.name,
        meshNode: lab,
        meshHost: "Pi 3",
        meshOnline: true,
        online: true,
        panels: [],
        state: "IDLE",
        alternateOf: isLocal ? original.id : undefined,
        connections,
      },
    ];
  }
  update(true);
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/manage/mesh/peer/**", (r) =>
    r.fulfill({ json: { nodeId: lab, items: [] } }),
  );
  await page.goto("/");
  await frame(page, { seq: 0, full: data });
  const entry = page.locator(".entry");
  await expect(entry).toHaveCount(1);
  await entry.click();
  await expect(page.locator(".printer-head h1")).toHaveText(original.name);
  update(false);
  await frame(page, { seq: 0, full: data });
  await expect
    .poll(() => decodeURIComponent(new URL(page.url()).hash))
    .toBe("#" + remote);
  await expect(page.locator(".printer-head h1")).toHaveText(original.name);
  update(true);
  await frame(page, { seq: 0, full: data });
  await expect(page).toHaveURL(/#a1$/);
  update(false);
  await frame(page, { seq: 0, full: data });
  await expect(page.locator(".printer-head")).not.toContainText("离线");
  await expect.poll(() => decodeURIComponent(new URL(page.url()).hash)).toBe("#" + remote);
  expect(writes).toEqual([]);
});

test("the compute center paints completed hosts while a slow one catches up", async ({
  page,
}) => {
  const model = center();
  await fixture(page, model);
  let slow = true;
  await page.route("**/manage/compute/center", (r) => {
    expect(r.request().headers()["x-lab-view"]).toBe("first");
    const hosts = model.hosts.map((h, i) =>
      i === 2 && slow ? { ...h, summary: undefined, status: "refreshing" } : h,
    );
    return r.fulfill({ json: { ...model, hosts } });
  });
  await page.goto("/#settings");
  await page
    .locator(".topology")
    .getByRole("button", { name: "计算中心" })
    .click();
  const pane = page.locator(".center");
  await expect(pane).toContainText("正在同步");
  await expect(pane.locator(".metrics strong").last()).toHaveText("43");
  slow = false;
  await expect(pane.locator(".metrics strong").last()).toHaveText("46");
  await expect(pane).not.toContainText("正在同步");
});

test("fragmented camera frames decode once and incomplete bytes never become a picture", async () => {
  const encode = (v: string) => new TextEncoder().encode(v);
  const part = (v: string) =>
    "--frame\r\nContent-Length: " + v.length + "\r\n\r\n" + v + "\r\n";
  const large = "a".repeat(280000);
  const first = part(large);
  const frames: Blob[] = [];
  await pictures(
    new ReadableStream({
      start(out) {
        for (let i = 0; i < first.length - 1; i += 137) {
          out.enqueue(
            encode(first.slice(i, Math.min(i + 137, first.length - 1))),
          );
        }
        out.enqueue(encode("\n" + part("intermediate").slice(0, 10)));
        out.enqueue(
          encode(
            part("intermediate").slice(10) +
              part("last") +
              part("unfinished").slice(0, -2),
          ),
        );
        out.close();
      },
    }),
    async (image) => {
      frames.push(image);
    },
  );
  expect(frames).toHaveLength(2);
  expect(await frames[0].text()).toBe(large);
  expect(await frames[1].text()).toBe("last");
  for (const invalid of [
    "x".repeat(256),
    "--frame\r\nContent-Length: 4000001\r\n\r\n",
  ]) {
    const body = new ReadableStream<Uint8Array>({
      start(out) {
        out.enqueue(encode(invalid));
        out.close();
      },
    });
    await expect(pictures(body, async () => {})).rejects.toThrow();
  }
});

test("a stalled camera marks the last frame and skips buffered JPEGs on recovery", async ({
  page,
}) => {
  await page.clock.install();
  const data = await prepare(page);
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "connection", {
      value: { saveData: true },
    });
    const original = window.fetch;
    let requests = 0;
    window.fetch = async (input, init) => {
      if (!String(input).endsWith("/live")) return original(input, init);
      document.body.dataset.slow =
        new Headers(init?.headers).get("x-lab-slow") ?? "";
      document.body.dataset.starts = String(++requests);
      if (requests === 3) return new Response(null, { status: 403 });
      const parts: BlobPart[] = [];
      for (const width of [110, 220, 330]) {
        const canvas = document.createElement("canvas");
        canvas.width = width;
        const jpeg = await new Promise<Blob>((resolve) =>
          canvas.toBlob((b) => resolve(b!), "image/jpeg"),
        );
        parts.push(
          "--frame\r\nContent-Length: " + jpeg.size + "\r\n\r\n",
          jpeg,
          "\r\n",
        );
      }
      const bytes = await new Blob(parts).arrayBuffer();
      return new Response(
        new ReadableStream({
          start(stream) {
            stream.enqueue(new Uint8Array(bytes, 0, 8));
            stream.enqueue(new Uint8Array(bytes, 8));
            init?.signal?.addEventListener("abort", () => stream.close());
          },
        }),
      );
    };
  });
  await page.goto("/#a1");
  await frame(page, { seq: 0, full: data });
  const img = page.locator(".camera .frame img");
  await expect(img).toHaveJSProperty("naturalWidth", 330);
  await expect(page.locator("body")).toHaveAttribute("data-slow", "1");
  for (let i = 1; i <= 3; i++) {
    await page.clock.fastForward(5000);
    await frame(page, {
      seq: i,
      changes: { timestamp: data.timestamp + 5 * i },
      removed: [],
    });
  }
  await expect(page.locator(".camera .delayed")).toContainText(
    /最后画面.*\d{2}:\d{2}:\d{2}/,
  );
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect(page.locator("body")).toHaveAttribute("data-starts", "2");
  await expect(img).toHaveJSProperty("naturalWidth", 330);
  await expect(page.locator(".camera .delayed")).toHaveCount(0);
  const saved = await img.getAttribute("src");
  await page.getByTitle("全屏查看").click();
  const old = data.devices[0];
  data.timestamp += 16;
  data.devices[0] = {
    ...old,
    panels: [],
    connection: "stale",
    meshOnline: false,
    online: false,
    canReprint: false,
    printQueue: null,
    state: "OFFLINE",
  };
  await frame(page, { seq: 0, full: data });
  await expect(img).toHaveAttribute("src", saved!);
  await expect(page.getByRole("dialog", { name: "现场画面" })).toContainText(
    "最后画面",
  );
  await expect(page.locator(".camera .delayed")).toContainText(
    /最后画面.*\d{2}:\d{2}:\d{2}/,
  );
  await page.keyboard.press("Escape");
  data.timestamp++;
  data.devices[0] = old;
  await frame(page, { seq: 0, full: data });
  await expect(page.locator("body")).toHaveAttribute("data-starts", "3");
  await expect(page.locator(".camera .frame")).toContainText("请检查权限");
  await expect(page.locator(".camera img")).toHaveCount(0);
  expect(
    await page.evaluate(
      async (url) =>
        fetch(url!).then(
          () => true,
          () => false,
        ),
      saved,
    ),
  ).toBe(false);
});

test("failed settings download leaves the live dashboard reachable", async ({
  page,
}) => {
  await page.route("**/assets/DashboardSettings-*.js", (r) =>
    r.abort("connectionreset"),
  );
  await page.goto("/");
  await expect(page.locator(".overview .device").first()).toBeVisible();
  await page.evaluate(() => {
    location.hash = "settings";
  });
  await expect(page.getByRole("alert")).toContainText("暂时无法打开设置");
  await page.getByRole("button", { name: "总览", exact: true }).click();
  await expect(page.locator(".overview .device").first()).toBeVisible();
  await page.unroute("**/assets/DashboardSettings-*.js");
  await page.evaluate(() => {
    location.hash = "settings";
  });
  await page.getByRole("button", { name: "重新加载看板" }).click();
  await expect(page.locator(".topology")).toBeVisible();
});

test("read-only telemetry follows a single printer without enabling physical controls", async ({ page }) => {
  const data = await prepare(page);
  const [printer] = data.devices;
  data.devices = [printer];
  Object.assign(printer, {
    id: "@" + lab + ":a1", meshNode: lab, meshHost: "Pi", entityId: "1".repeat(64),
    name: "A1", state: "OFFLINE", online: false, connection: "stale", lastState: "RUNNING",
    progress: 42, meshOnline: true, canReprint: false, jobId: null, errors: [], panels: ["camera"],
    telemetryOnly: true, updated: data.timestamp,
  });
  await page.route("**/api/v1/overview", (route) => route.fulfill({ json: data }));
  await page.goto("/");
  const nav = page.locator("#list-3d .entry");
  await expect(nav).toHaveCount(1);
  await expect(nav).toContainText("打印中 · 只读");
  await expect(page.locator(".device-heading")).toContainText("1 只读");
  await expect(nav).toContainText("42%");
  const card = page.locator("#overview-running .printer-card");
  await expect(card).toContainText("42%");
  await expect(card).not.toContainText(/预计|上次状态/);
  await frame(page, { seq: 0, full: data });
  await frame(page, { seq: 1, changes: {}, removed: [], rows: [[0, { progress: 45 }, []]] });
  await expect(card).toContainText("45%");
  await card.click();
  await expect(page.locator(".printer-page")).toContainText("暂不可操作");
  await expect(page.locator(".printer-page .new-job")).toHaveCount(0);
  // Browser alerts are a local preference. No enabled physical switch may survive.
  const switches = page.locator(".printer-page [role=switch]:enabled");
  await expect(switches).toHaveCount(1);
  await expect(switches).toHaveAccessibleName("浏览器提醒");
  await expect(page.locator(".printer-page .speed-control")).toHaveCount(0);
  await frame(page, { seq: 2, changes: { timestamp: data.timestamp + 1 }, removed: [],
    rows: [[0, {}, ["telemetryOnly"]]] });
  await expect(nav).toContainText("待更新");
  await expect(nav).not.toContainText("只读");
  await expect(page.locator(".printer-page")).toContainText("上次状态 · 打印中 45%");
  await frame(page, { seq: 3, changes: { timestamp: data.timestamp + 2 }, removed: [],
    rows: [[0, { state: "RUNNING", online: true, connection: "live", meshOnline: true, progress: 48 }, []]] });
  await expect(nav).toHaveCount(1);
  await expect(nav).toContainText("打印中 48%");
  await expect(page.locator(".device-heading")).toContainText("1 / 1 在线");
});

test("a read-only photo printer does not hide the online count or enable uploads", async ({ page }) => {
  const data = await prepare(page);
  const [first, , photo] = data.devices;
  data.devices = [first, photo];
  Object.assign(photo, {
    telemetryOnly: true, online: false, connection: "stale", state: "OFFLINE",
    lastState: "IDLE", updated: data.timestamp, meshOnline: true, photoJobs: [],
  });
  await page.route("**/api/v1/overview", (route) => route.fulfill({ json: data }));
  await page.goto("/");
  await expect(page.locator(".device-heading")).toContainText("1 在线 · 1 只读");
  await expect(page.locator(".row.title .summary")).toContainText("1 / 2 在线");
  await expect(page.locator(".row.title .summary")).toContainText("1 只读");
  await page.locator("#list-photo .entry").click();
  await expect(page.locator(".photo-identity")).toContainText("空闲 · 只读");
  await expect(page.locator(".new-job")).toHaveCount(0);
});

test("the overview retains a waiting card until a fresh observation replaces it", async ({ page }) => {
  const data = await prepare(page);
  const [printer, idle] = data.devices;
  data.devices = [printer, idle];
  for (const d of data.devices) {
    Object.assign(d, {
      online: false, connection: "stale", meshOnline: false, state: "OFFLINE",
      lastState: d === printer ? "RUNNING" : "IDLE", canReprint: false, jobId: null,
      errors: [], panels: [], updated: data.timestamp - 60,
    });
  }
  printer.progress = 43;
  await page.route("**/api/v1/overview", (route) => route.fulfill({ json: data }));
  await page.goto("/");
  const waiting = page.locator("#overview-waiting .printer-card");
  await expect(waiting).toHaveCount(1);
  await expect(waiting).toContainText("上次状态 · 打印中 43%");
  await expect(page.locator(".row.title .summary")).toContainText("2 待更新");
  await expect(page.locator(".row.title .summary")).not.toContainText("工作中");
  await expect(page.locator("#overview-running")).toHaveCount(0);
  await frame(page, { seq: 0, full: data });
  await frame(page, { seq: 1, changes: { timestamp: data.timestamp + 2 }, removed: [],
    rows: [[0, { state: "RUNNING", online: true, meshOnline: true, connection: "live",
      progress: 51, updated: data.timestamp + 2 }, ["lastState"]]] });
  await expect(waiting).toHaveCount(0);
  await expect(page.locator("#overview-running .printer-card")).toContainText("51%");
  await expect(page.locator(".device-group .printer-card")).toHaveCount(1);
});
