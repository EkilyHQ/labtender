import fs from "node:fs";
import { fixture as studio, center } from "./computeFixture";
import { test, expect, type Page } from "@playwright/test";

const before = !!process.env.CACHE_BASELINE;
const dir = process.env.LOCAL_FIRST_QA ? "artifacts/local-qa/local-first/" : "artifacts/local-qa/cache13/";
const sample = ["收纳盒底座", "抽屉分隔板", "旋钮外壳", "相机支架"].map(
  (name, i) => ({
    sha256: "abcd"[i].repeat(64),
    size: (i + 1) * 1024 ** 2,
    uses: [
      {
        kind: "archive",
        record: 42 + i,
        open: false,
        plate: 1,
        device: "a1",
        printer: "Bambu Lab A1",
        at: 1797500000 + i * 1234,
        filename: name + ".gcode.3mf",
        task: name,
      },
    ],
  }),
);

async function open(page: Page, width = 1340, freeze = true) {
  await page.setViewportSize({ width, height: width < 500 ? 844 : 810 });
  if (before)
    await page.route(/\/(assets\/[^?]+)?$/, (r) => {
      const path =
        dir +
        "before/" +
        (new URL(r.request().url()).pathname.slice(1) || "index.html");
      return fs.existsSync(path) ? r.fulfill({ path }) : r.continue();
    });
  await page.addInitScript(() =>
    Object.assign(window, {
      EventSource: class {
        constructor() {
          Object.assign(window, { demoStream: this });
        }
      },
    }),
  );
  const data = await (await page.request.get("/api/v1/overview")).json();
  data.demo = false;
  if (freeze) {
    const at = new Date("2026-12-18T05:15:00+08:00");
    await page.clock.setFixedTime(at);
    const original = data.timestamp;
    data.timestamp = at.getTime() / 1000;
    for (const d of data.devices)
      if (d.updated)
        d.updated = data.timestamp - Math.round(original - d.updated);
  }
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: true } }),
  );
  await page.route("**/cover", (r) =>
    r.fulfill({ path: "dist/sample-cover.svg", contentType: "image/svg+xml" }),
  );
  const access = page.waitForResponse("**/api/v1/access");
  await page.goto("/");
  await access;
  await expect(page.locator(".studio-report")).toBeVisible();
  return data;
}
async function go(page: Page, id: string) {
  await page.evaluate((hash) => {
    location.hash = hash;
  }, id);
}
function gate() {
  let release!: () => void;
  const wait = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { wait, release };
}
async function capture(page: Page, name: string) {
  expect(
    await page.evaluate(() => document.body.scrollWidth <= innerWidth),
  ).toBeTruthy();
  if (process.env.CACHE_GALLERY)
    await page.screenshot({
      path: dir + name + (before ? "-before" : "-after") + ".png",
      animations: "disabled",
    });
}

for (const width of [1340, 390])
  test(
    "directory survives a slow return and is replaced in place " + width,
    async ({ page }) => {
      const hold = gate(),
        modes: string[] = [];
      let slow = false;
      await page.route("**/api/v1/files", async (r) => {
        modes.push(r.request().headers()["x-lab-view"] || "");
        if (slow) await hold.wait;
        await r.fulfill({ json: { items: sample.slice(0, slow ? 4 : 3) } });
      });
      await open(page, width);
      const tiles = page.locator(".file-grid .file");
      await go(page, "files");
      await expect(tiles).toHaveCount(3);
      await go(page, "materials");
      await expect(page.locator(".supply").first()).toBeVisible();
      slow = true;
      const request = page.waitForRequest("**/api/v1/files");
      await go(page, "files");
      await request;
      try {
        if (before) await expect(page.getByText("正在读取文件…")).toBeVisible();
        else {
          await expect(tiles).toHaveCount(3);
      await expect(page.getByRole("button", {name:/^文件同步详情/})).toHaveCount(0);
          await expect(page.locator(".import-files")).toBeDisabled();
        }
        await capture(page, "files-" + width);
        if (!before) {
          await page.getByRole("searchbox").fill("收纳盒");
          await expect(tiles).toHaveCount(1);
        }
      } finally {
        hold.release();
      }
      if (!before) {
        await expect(page.getByRole("button",{name:/^文件同步详情/})).toHaveCount(0);
        await expect(page.getByRole("searchbox")).toHaveValue("收纳盒");
        await expect(tiles).toHaveCount(1);
        await page.getByRole("searchbox").clear();
        expect(modes).toEqual(["first", "first"]);
      }
      await expect(tiles).toHaveCount(4);
      await expect(tiles.filter({ hasText: "相机支架" })).toHaveCount(1);
    },
  );

test("clock rollback retains a read-only directory until access changes", async ({ page }) => {
  test.skip(before);
  const hold = gate();
  let reads = 0;
  await page.route("**/api/v1/files", async (route) => {
    const first = ++reads === 1;
    if (!first) await hold.wait;
    await route.fulfill({ json: { items: first ? sample : [] } });
  });
  const data = await open(page);
  const fire = (viewScope: string) => page.evaluate(
    (value) => (window as any).demoStream.onmessage({ data: JSON.stringify(value) }),
    { ...data, viewScope, timestamp: ++data.timestamp },
  );
  await fire("studio-A");
  const tiles = page.locator(".file-grid .file");
  await go(page, "files");
  await expect(tiles).toHaveCount(4);
  await go(page, "materials");
  await expect(page.locator(".supply").first()).toBeVisible();
  await page.clock.setFixedTime(new Date("2026-12-18T05:10:00+08:00"));
  try {
    await go(page, "files");
    await expect.poll(() => reads).toBe(2);
    await expect(tiles).toHaveCount(4);
    await expect(page.locator(".import-files")).toBeDisabled();
    await fire("studio-B");
    await expect.poll(() => reads).toBe(3);
    await expect(tiles).toHaveCount(0);
  } finally {
    hold.release();
  }
  await expect(page.locator(".icon[aria-label=刷新文件]")).toBeEnabled();
  await expect(tiles).toHaveCount(0);
});

test("history retains only finished rows while the device request is pending", async ({
  page,
}) => {
  const hold = gate();
  let slow = false;
  await page.route("**/api/v1/print-history?*", async (r) => {
    if (slow) await hold.wait;
    await r.continue();
  });
  await open(page);
  await go(page, "a1");
  const lines = page.locator(".task-list .history-line");
  await expect(lines).toHaveCount(3);
  await go(page, "materials");
  await expect(page.locator(".supply").first()).toBeVisible();
  slow = true;
  const pending = page.waitForRequest("**/api/v1/print-history?*");
  await go(page, "a1");
  await pending;
  try {
    await expect(lines).toHaveCount(before ? 0 : 3);
    if (!before) {
      await lines.first().click();
      const modal = page.getByRole("dialog", {name:/历史任务详情/});
      await expect(modal).toBeVisible();
      await expect(modal.locator("a[download],input")).toHaveCount(0);
      await expect(modal.getByRole("button",{ name:/重新打印|再次打印/ })).toHaveCount(0);
      await page.keyboard.press("Escape");
      await expect(page.getByRole("button", {name:/^历史同步详情/})).toHaveCount(0);
    }
    await capture(page, "history");
  } finally {
    hold.release();
  }
  await expect(lines.first()).toBeEnabled();
  await expect(lines).toHaveCount(3);
});

test("materials show previous rolls until the live response arrives", async ({
  page,
}) => {
  let slow = false;
  const hold = gate();
  await page.route("**/api/v1/materials", async (r) => {
    if (slow) await hold.wait;
    await r.continue();
  });
  await open(page);
  const rolls = page.locator(".supply:not(.ribbon)");
  await go(page, "materials");
  await expect(rolls).toHaveCount(9);
  await go(page, "a1");
  await expect(page.locator(".history-line").first()).toBeVisible();
  slow = true;
  const pending = page.waitForRequest("**/api/v1/materials");
  await go(page, "materials");
  await pending;
  try {
    await expect(rolls).toHaveCount(before ? 0 : 9);
    if (!before)
      await expect(page.getByRole("button", {name:/^耗材同步详情/})).toHaveCount(0);
    await capture(page, "materials");
  } finally {
    hold.release();
  }
  await expect(rolls).toHaveCount(9);
  await expect(page.getByText(/后台更新中/)).toHaveCount(0);
});

test("a disk snapshot revalidates once, permission loss drops both copies", async ({
  page,
}) => {
  test.skip(before);
  const hold = gate(),
    modes: string[] = [];
  let revoked = false;
  await page.route("**/api/v1/files", async (r) => {
    const mode = r.request().headers()["x-lab-view"];
    modes.push(mode);
    if (revoked) return r.fulfill({ status: 403 });
    if (mode === "first")
      return r.fulfill({
        headers: { "X-Lab-Refreshing": "1" },
        json: {
          items: sample.slice(0, 2),
          sync: { snapshots: 1, refreshing: 1, oldest: 1797500000 },
        },
      });
    await hold.wait;
    await r.fulfill({ json: { items: sample } });
  });
  await open(page);
  await go(page, "files");
  const tiles = page.locator(".file-grid .file");
  try {
    await expect(tiles).toHaveCount(2);
      await expect(page.getByRole("button", {name:/^文件同步详情/})).toHaveCount(0);
  } finally {
    hold.release();
  }
  await expect(tiles).toHaveCount(4);
  expect(modes).toEqual(["first", "settle"]);
  revoked = true;
  await page.getByRole("button", { name: "刷新文件" }).click();
  await expect(tiles).toHaveCount(0);
  await expect(page.getByText(/无法访问文件|暂时无法读取文件列表/)).toBeVisible();
  await go(page, "materials");
  await expect(page.locator(".supply").first()).toBeVisible();
  await go(page, "files");
  await expect(page.getByText(/无法访问文件|暂时无法读取文件列表/)).toBeVisible();
  await expect(tiles).toHaveCount(0);
});

test("overview keeps the studio report and timeline during revalidation", async ({
  page,
}) => {
  const hold = gate();
  let slow = false;
  await page.route("**/api/v1/studio-report?*", async (r) => {
    if (slow) await hold.wait;
    await r.continue();
  });
  await page.route("**/api/v1/print-timeline?*", async (r) => {
    if (slow) await hold.wait;
    await r.continue();
  });
  await open(page);
  const count = page.locator(".studio-report .count");
  await expect(count).toBeVisible();
  const txt = await count.innerText();
  await go(page, "materials");
  await expect(page.locator(".supply").first()).toBeVisible();
  slow = true;
  const pending = page.waitForRequest("**/api/v1/studio-report?*");
  await go(page, "");
  await pending;
  try {
    if (before) await expect(count).toHaveCount(0);
    else {
      await expect(count).toHaveText(txt);
      await expect(page.getByRole("button", {name:/^战报同步详情/})).toHaveCount(0);
      await expect(page.locator(".gantt")).toBeVisible();
    }
    await capture(page, "overview");
  } finally {
    hold.release();
  }
  await expect(count).toHaveText(txt);
  await expect(page.locator(".studio-report")).not.toContainText("后台更新中");
});

test("a disconnected status stream preserves safe rows, restores on fresh telemetry and never writes", async ({
  page,
}) => {
  await page.clock.install();
  const state = await open(page, 1340, false);
  let writes = 0;
  page.on("request", (request) => {
    if (request.method() !== "GET" && request.method() !== "HEAD") writes++;
  });
  await go(page, "a1");
  const rows = page.locator(".history-line");
  await expect(rows).toHaveCount(3);
  await page.route("**/api/v1/overview", (r) => r.abort());
  await page.route("**/api/v1/print-history?*", (r) =>
    r.fulfill({ status: 503 }),
  );
  await page.clock.fastForward(16000);
  if (before)
    await expect(
      page.getByText("看板连接中断，正在尝试重新连接…"),
    ).toBeVisible();
  else {
    await expect(page.locator(".printer-head")).toContainText("更新于");
    await expect(page.getByText(/看板正在重连.*上次同步/)).toHaveCount(0);
    await expect(rows).toHaveCount(3);
    await expect(rows.first()).toBeEnabled();
    await expect(page.locator(".task-line, .camera video:visible")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "新建任务" })).toHaveCount(0);
  }
  await capture(page, "disconnect");
  if (before) return;
  await page.unroute("**/api/v1/print-history?*");
  await page.evaluate(
    (data) =>
      (window as any).demoStream.onmessage({ data: JSON.stringify(data) }),
    { ...state, timestamp: state.timestamp + 17 },
  );
  await expect(rows.first()).toBeEnabled();
  await expect(page.locator(".camera")).toHaveCount(1);
  await expect(page.getByText(/看板正在重连.*上次同步/)).toHaveCount(0);
  expect(writes).toBe(0);
});

test("a cold local response cannot erase a previous mixed directory while waiting for the peer", async ({
  page,
}) => {
  test.skip(before);
  const hold = gate();
  let ready = false;
  await page.route("**/api/v1/files", async (r) => {
    if (!ready) return r.fulfill({ json: { items: sample } });
    if (r.request().headers()["x-lab-view"] === "first")
      return r.fulfill({
        json: { items: [], partial: true, sync: { refreshing: 1 } },
        headers: { "x-lab-refreshing": "1" },
      });
    await hold.wait;
    await r.fulfill({ json: { items: sample.slice(1) } });
  });
  await open(page);
  const tiles = page.locator(".file-grid .file");
  await go(page, "files");
  await expect(tiles).toHaveCount(4);
  await go(page, "materials");
  await expect(page.locator(".supply").first()).toBeVisible();
  ready = true;
  const settle = page.waitForRequest(
    (r) =>
      r.url().endsWith("/api/v1/files") &&
      r.headers()["x-lab-view"] === "settle",
  );
  await go(page, "files");
  try {
    await settle;
    await expect(tiles).toHaveCount(4);
    await expect(tiles.first()).toBeEnabled();
    await expect(tiles.first()).toHaveAttribute("draggable", "false");
      await expect(page.getByRole("button", {name:/^文件同步详情/})).toHaveCount(0);
  } finally {
    hold.release();
  }
  await expect(tiles).toHaveCount(3);
  await expect(tiles.first()).toBeEnabled();
});

test("changing the pairing scope drops the visible cache and ignores delayed replies", async ({
  page,
}) => {
  test.skip(before);
  const state = await open(page);
  const fire = (viewScope: string) =>
    page.evaluate(
      (data) =>
        (window as any).demoStream.onmessage({ data: JSON.stringify(data) }),
      { ...state, viewScope, timestamp: ++state.timestamp },
    );
  await fire("pair-A");
  const hold = gate();
  const second = gate();
  let n = 0;
  await page.route("**/api/v1/files", async (r) => {
    const call = ++n;
    if (call === 2) await hold.wait;
    if (call > 2) await second.wait;
    await r.fulfill({ json: { items: call > 2 ? [] : sample } });
  });
  const tiles = page.locator(".file-grid .file");
  await go(page, "files");
  await expect(tiles).toHaveCount(4);
  await go(page, "materials");
  await expect(page.locator(".supply").first()).toBeVisible();
  await go(page, "files");
  try {
    await expect(tiles.first()).toBeEnabled();
    await expect(tiles.first()).toHaveAttribute("draggable", "false");
    await fire("pair-B");
    await expect(tiles).toHaveCount(0);
    await expect.poll(() => n).toBe(3);
  } finally {
    hold.release();
    second.release();
  }
  await expect(page.locator(".icon[aria-label=刷新文件]")).toBeEnabled();
  await expect(tiles).toHaveCount(0);
});

test("materials with an untrusted row owner are excluded from both renders", async ({
  page,
}) => {
  test.skip(before);
  const data = await open(page);
  const nodeId = "a".repeat(32);
  await page.evaluate(
    (value) =>
      (window as any).demoStream.onmessage({ data: JSON.stringify(value) }),
    {
      ...data,
      sharedNodes: [{ nodeId, name: "Guest" }],
      timestamp: data.timestamp + 1,
    },
  );
  const supplies = await (await page.request.get("/api/v1/materials")).json();
  await page.route("**/manage/mesh/peer/*/api/v1/materials", (r) =>
    r.fulfill({
      json: {
        nodeId,
        items: [
          { ...supplies.items[0], nodeId: "c".repeat(32), name: "错误归属" },
        ],
      },
    }),
  );
  for (let i = 0; i < 2; i++) {
    await go(page, "materials");
    await expect(page.locator(".supply:not(.ribbon)")).toHaveCount(9);
      await expect(page.getByRole("button", {name:/^耗材同步详情/})).toHaveCount(0);
    await expect(page.getByText(/错误归属/)).toHaveCount(0);
    await go(page, "files");
    await expect(
      page.getByRole("heading", { name: "文件", exact: true }),
    ).toBeVisible();
  }
});

test("topology and compute center retain safe summaries while each request is pending", async ({
  page,
}) => {
  test.skip(before);
  const model = center();
  await studio(page, model);
  await page.goto("/");
  await expect(page.locator(".studio-report .count")).toBeVisible();
  await go(page, "settings");
  const map = page.locator(".topology");
  const compute = map.getByRole("button", { name: "计算中心", exact: true });
  const constraints = map.getByRole("button", {
    name: "本机限制",
    exact: true,
  });
  await expect(map.locator(".map-host")).toHaveCount(4);
  await compute.click();
  await expect(constraints).toBeEnabled();
  await go(page, "materials");
  await expect(page.locator(".supply").first()).toBeVisible();
  const hosts = gate(),
    jobs = gate();
  await page.route("**/manage/nodes", async (r) => {
    await hosts.wait;
    await r.fallback();
  });
  await page.route("**/manage/compute/center", async (r) => {
    await jobs.wait;
    await r.fallback();
  });
  await go(page, "settings");
  try {
    await page.getByRole("button", {name:/^拓扑同步详情/}).click();
    await expect(page.getByRole("dialog", {name:"拓扑同步详情"})).toContainText("后台更新中");
    await page.keyboard.press("Escape");
    await expect(map.locator(".map-host")).toHaveCount(4);
    await map.locator(".map-host").first().click({ timeout: 2500 });
    await expect(page.getByRole("dialog", { name: "主机详情" })).toHaveCount(0);
    await compute.click();
    await page.getByRole("button", {name:/^计算中心同步详情/}).click();
    await expect(page.getByRole("dialog", {name:"计算中心同步详情"})).toContainText("只读快照");
    await page.keyboard.press("Escape");
    await expect(map.locator(".metrics strong").first()).toHaveText("734");
    await expect(constraints).toHaveCount(0);
    hosts.release();
    await expect(page.getByRole("button",{name:/^拓扑同步详情/})).toHaveCount(0);
    await expect(constraints).toHaveCount(0);
    jobs.release();
    await expect(constraints).toBeEnabled();
    await expect(map.locator(".center")).not.toContainText("只读快照");
  } finally {
    hosts.release();
    jobs.release();
  }
});

test("an access denial inside a merged directory removes its remembered rows even when another peer is slow", async ({
  page,
}) => {
  test.skip(before);
  const hold = gate();
  let phase = 0;
  await page.route("**/api/v1/files", async (r) => {
    if (phase === 0) return r.fulfill({ json: { items: sample } });
    if (phase === 1)
      return r.fulfill({
        json: {
          items: sample.slice(1),
          partial: true,
          sync: { denied: true, refreshing: 0 },
        },
      });
    await hold.wait;
    await r.fulfill({ json: { items: [] } });
  });
  await open(page);
  const tiles = page.locator(".file-grid .file");
  await go(page, "files");
  await expect(tiles).toHaveCount(4);
  phase = 1;
  await page.getByRole("button", { name: "刷新文件" }).click();
  await expect(tiles).toHaveCount(3);
  await go(page, "materials");
  await expect(page.locator(".supply").first()).toBeVisible();
  phase = 2;
  const pending = page.waitForRequest("**/api/v1/files");
  await go(page, "files");
  try {
    await pending;
    await expect(page.getByText("正在读取文件…")).toBeVisible();
    await expect(tiles).toHaveCount(0);
  } finally {
    hold.release();
  }
  await expect(page.getByText("正在读取文件…")).toHaveCount(0);
});

test("directory snapshots can be inspected but are outside all bulk and edit selections", async ({
  page,
}) => {
  test.skip(before);
  let writes = 0;
  await open(page);
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().includes("/manage/files"))
      writes++;
  });
  const old = {
    sha256: sample[1].sha256,
    size: 1024 ** 2,
    snapshotOnly: true,
    snapshotAt: 1797500000,
    uses: [
      {
        kind: "cached",
        plate: 1,
        filename: "远程底盘.gcode.3mf",
        device: "@" + "e".repeat(32) + ":a1",
        printer: "A1 · 树莓派",
        at: 1797500000,
      },
    ],
  };
  await page.route("**/api/v1/files", (r) =>
    r.fulfill({
      json: {
        items: [sample[0], old],
        organization: { revision: 1, folders: [], placements: {} },
        partial: true,
        sync: { snapshots: 1, oldest: 1797500000, refreshing: 0 },
      },
    }),
  );
  await go(page, "files");
  const tiles = page.locator(".file-grid .file");
  const remote = tiles.filter({ hasText: "远程底盘" });
  const local = tiles.filter({ hasText: "收纳盒" });
  await expect(tiles).toHaveCount(2);
  await expect(remote).toHaveAttribute("draggable", "false");
  await expect(local).toHaveAttribute("draggable", "true");
  await remote.click({ button: "right" });
  await expect(page.locator(".file-menu")).toHaveCount(0);
  await remote.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("文件信息");
  await expect(dialog).toContainText("暂时无法读取原件");
  await expect(dialog.getByRole("button", { name: "新建任务" })).toHaveCount(0);
  await page.keyboard.press("Escape");
  await page.keyboard.press("Control+a");
  await expect(page.locator(".selected-items")).toContainText("已选 1 项");
  await expect(remote).toBeDisabled();
  await expect(local).toHaveAttribute("aria-pressed", "true");
  await page.keyboard.press("Escape");
  await expect(remote).toBeEnabled();
  expect(writes).toBe(0);
});

test("offline pages remain read-only and paginate from local history", async ({ page }) => {
  await page.route("**/api/v1/print-history?*", async (route) => {
    const older = new URL(route.request().url()).searchParams.has("before");
    const data = await (await page.request.get("/api/v1/print-history?device=a1&limit=10")).json();
    const item = data.items.find((row: any) => !row.open);
    await route.fulfill({
      headers: { "X-Lab-Snapshot": "1797541200" },
      json: { items: [{ ...item, id: older ? 4 : 13, task: older ? "抽屉分隔板" : "收纳盒底座" }],
              localHistory: true, more: !older },
    });
  });
  await open(page);
  await go(page, "a1");
  const rows = page.locator(".task-list .history-line");
  await expect(rows.first()).toBeEnabled();
  const more = page.getByRole("button", { name: "加载更早的任务" });
  if (!before) {
    await expect(more).toBeVisible();
    await more.click();
    await expect(rows).toHaveCount(2);
    await rows.last().click();
    const modal = page.getByRole("dialog", {name:/历史任务详情.*抽屉分隔板/});
    await expect(modal).toBeVisible();
    await expect(modal.locator("a[download],input")).toHaveCount(0);
    await expect(modal.getByRole("button",{ name:/重新打印|再次打印/ })).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(more).toHaveCount(0);
  }
  await rows.last().scrollIntoViewIfNeeded();
  await capture(page, "offline");
});
