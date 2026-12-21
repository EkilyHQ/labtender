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
  await expect(page.getByText(/看板正在重连.*上次同步/)).toBeVisible();
  await expect(page.locator(".camera,.task-line")).toHaveCount(0);
  await expect(name).toHaveText("重新读取");
  await frame(page, { seq: 0, full: { ...data, timestamp: stamp + 18 } });
  await expect(page.getByText(/看板正在重连.*上次同步/)).toHaveCount(0);
  await expect(page.locator(".task-line")).toBeVisible();
  expect(writes).toEqual([]);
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
  await expect(page.getByText(/看板正在重连.*上次同步/)).toBeVisible();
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
    await expect(previous).toContainText("上次记录");
    await expect(previous).toBeDisabled();
    await tiles.filter({ hasText: "已核对原件" }).click();
    await expect(page.locator(".selected-items")).toContainText("移入回收站");
    await page.keyboard.press("Escape");
  } finally {
    release();
  }
  await expect(previous).toBeEnabled();
  await expect(previous).not.toContainText("上次记录");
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

test("relay and offline members are distinct, an explicit device never silently switches queues", async ({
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
    },
  ];
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/manage/mesh/peer/**", (r) =>
    r.fulfill({ json: { nodeId: lab, items: [] } }),
  );
  await page.goto("/");
  await frame(page, { seq: 0, full: data });
  await page.getByRole("button", { name: /工作室同步详情.*3\/4/ }).click();
  const dialog = page.getByRole("dialog", { name: "工作室同步详情" });
  await expect(dialog).toContainText("经 工作台 中转");
  await expect(dialog).toContainText("离线 · 设备快照");
  await page.keyboard.press("Escape");
  await page.evaluate(() => {
    location.hash = "a1";
  });
  await expect(page.locator(".printer-head h1")).toHaveText(printer.name);
  await page.getByRole("button", { name: "切换到 树莓派" }).click();
  await expect(page.locator(".printer-head h1")).toHaveText("A1 · 树莓派");
  await page.getByRole("button", { name: /设备同步详情.*中转连接/ }).click();
  await expect(
    page.getByRole("dialog", { name: "设备同步详情" }),
  ).toContainText("队列仍由 树莓派 管理");
  expect(
    await page.evaluate(() => document.body.scrollWidth <= innerWidth),
  ).toBeTruthy();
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
  await expect(page.locator(".camera .delayed")).toContainText("画面延迟");
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect(page.locator("body")).toHaveAttribute("data-starts", "2");
  await expect(img).toHaveJSProperty("naturalWidth", 330);
  await expect(page.locator(".camera .delayed")).toHaveCount(0);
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
  await expect(page.getByRole("alert")).toContainText("选项未能加载");
  await page.getByRole("button", { name: "总览", exact: true }).click();
  await expect(page.locator(".overview .device").first()).toBeVisible();
  await page.unroute("**/assets/DashboardSettings-*.js");
  await page.evaluate(() => {
    location.hash = "settings";
  });
  await page.getByRole("button", { name: "重新加载看板" }).click();
  await expect(page.locator(".topology")).toBeVisible();
});
