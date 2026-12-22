import { test, expect, type Page } from "@playwright/test";
import type { PhotoEntry, Source } from "../src/dataset";

const host = "a".repeat(32),
  guest = "b".repeat(32);
function row(n: number, label: PhotoEntry["label"] = "pending"): PhotoEntry {
  const captured = 1797300000 - 240 * n;
  return {
    id: n.toString(16).padStart(32, "0"),
    revision: 1,
    device: "a1",
    printer: "A1 工作台",
    captured,
    source: "web",
    origin: "queue",
    plate: 1,
    bed: "纹理 PEI 打印板",
    label,
    shared: true,
    excluded: false,
    trashed: 0,
    history:
      label === "pending"
        ? []
        : [{ at: captured + 60, actor: "工作室", label }],
    task: { record: n, entry: n + 12, sha256: "a".repeat(64) },
  };
}
async function board(
  page: Page,
  options: {
    manager?: boolean;
    fail?: boolean;
    rows?: number;
    models?: boolean;
  } = {},
) {
  const data = await (await page.request.get("/api/v1/overview")).json();
  data.demo = false;
  data.sharedNodes = [{ nodeId: guest, name: "工作站" }];
  const sources: Source[] = [
    {
      node: host,
      name: "切片主机",
      place: "上海",
      online: true,
      local: true,
      writable: true,
      items:
        options.rows == null
          ? [row(1), row(2), row(3, "occupied")]
          : Array.from({ length: options.rows }, (_, i) => row(i + 1)),
      copies: [
        {
          node: guest,
          name: "工作站",
          place: "南宁",
          status: "verified",
          different: true,
          online: true,
        },
      ],
    },
    {
      node: guest,
      name: "工作站",
      place: "南宁",
      online: true,
      local: false,
      writable: true,
      items:
        options.rows == null
          ? [{ ...row(4), printer: "X2D", device: "x2d" }]
          : [],
      status: "live",
      backup: "verified",
    },
  ];
  const control = { conflict: false, fail: !!options.fail };
  const calls: { path: string; data: any }[] = [];
  await page.addInitScript(() =>
    Object.assign(window, {
      EventSource: class extends EventTarget {
        constructor() {
          super();
          Object.assign(window, { studioStream: this });
        }
        close() {}
      },
    }),
  );
  await page.route("**/api/v1/**", (r) => {
    const path = new URL(r.request().url()).pathname;
    if (path.endsWith("/overview")) return r.fulfill({ json: data });
    if (path.endsWith("/access"))
      return r.fulfill({ json: { manage: options.manager !== false } });
    if (path.endsWith("/files"))
      return r.fulfill({
        json: {
          items: [],
          organization: { revision: 0, folders: [], placements: {} },
        },
      });
    return r.abort();
  });
  await page.route("**/manage/**", (r) => {
    const path = new URL(r.request().url()).pathname;
    if (path === "/manage/chat") return r.fallback();
    if (path === "/manage/bed-ai")
      return options.models
        ? r.fallback()
        : r.fulfill({
            json: { enabled: false, cameras: [], jobs: [], workers: [] },
          });
    if (!path.startsWith("/manage/dataset/"))
      throw new Error("unexpected request " + path);
    expect(r.request().method()).toBe("POST");
    expect(r.request().headers()["x-labtender"]).toBe("manage");
    const b = r.request().postDataJSON();
    const op = path.split("/").pop()!;
    calls.push({ path: op, data: b });
    if (op === "list")
      return control.fail
        ? r.fulfill({ status: 503, json: { detail: "暂时无法读取数据" } })
        : r.fulfill({ json: { sources, retentionDays: 30 } });
    if (op === "edit") {
      const s = sources.find((s) => s.node === b.node)!;
      expect(s.writable).toBeTruthy();
      for (const c of b.changes) {
        const photo = s.items.find((p) => p.id === c.id)!;
        expect(c.revision).toBe(photo.revision);
        photo.revision++;
        if (control.conflict) {
          control.conflict = false;
          photo.label = "uncertain";
          photo.history.push({
            label: photo.label,
            actor: "工作站",
            at: 1797310000,
          });
          return r.fulfill({
            status: 409,
            json: { detail: "照片已由其他成员更新，请刷新后核对" },
          });
        }
        if (b.value === "purge") s.items.splice(s.items.indexOf(photo), 1);
        else if (b.value === "trash" || b.value === "restore")
          photo.trashed = b.value === "trash" ? 1797310000 : 0;
        else if (b.value === "exclude" || b.value === "include")
          photo.excluded = b.value === "exclude";
        else {
          photo.label = b.value;
          photo.history.push({
            label: photo.label,
            actor: "切片主机",
            at: 1797310000,
          });
        }
      }
      return r.fulfill({ json: { ok: true } });
    }
    if (op === "export")
      return r.fulfill({ body: "PK", contentType: "application/zip" });
    expect(["thumb", "image"]).toContain(op);
    return r.fulfill({
      body: Buffer.from(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
        "base64",
      ),
      contentType: "image/png",
    });
  });
  await page.goto("/#dataset");
  const shots = page.locator(".gallery .shot");
  const nav = page.getByRole("navigation", { name: "主导航" });
  const areas = page.getByRole("navigation", { name: "文件导航" });
  const viewer = page.getByRole("dialog", { name: "清床照片详情" });
  const openPhotos = async (trash = false) => {
    if (!trash) {
      await page.getByRole("button", { name: "按设备浏览" }).click();
      return;
    }
    if (!(await nav.isVisible())) await page.getByLabel("设备导航").click();
    await nav.getByRole("button", { name: "文件", exact: true }).click();
    await areas.getByText("回收站", { exact: true }).click();
  };
  return { shots, sources, calls, nav, areas, viewer, openPhotos, control, data };
}
test("one collection, paired source edits, corrections and quick labels never skip a pending image", async ({
  page,
}) => {
  const { shots, viewer, sources, control, calls } = await board(page);
  await expect(shots).toHaveCount(4);
  await expect(page.locator(".summary")).toContainText("3待标注");
  await expect(page.locator("details.health")).toContainText(
    "本机照片已在异地备份",
  );
  await page.getByLabel("筛选地点").selectOption("南宁");
  await expect(shots).toHaveCount(1);
  await shots.first().click();
  await expect(viewer.getByText("安全", { exact: false })).toBeEnabled();
  control.conflict = true;
  await page.keyboard.press("1");
  await expect(viewer.getByRole("alert")).toContainText("其他成员更新");
  expect(sources[1].items[0].label).toBe("uncertain");
  await viewer.getByRole("button", { name: /危险/ }).click();
  await expect(viewer).toContainText(/标注历史.*2 条/);
  await viewer.getByText(/标注历史/).click();
  await expect(viewer.locator("details .copy")).toHaveCount(2);
  await page.keyboard.press("Escape");
  await page.getByLabel("筛选地点").selectOption("");
  await page.getByLabel("筛选照片设备").selectOption(host + "/a1");
  await page.getByLabel("标注状态").selectOption("pending");
  await expect(shots).toHaveCount(2);
  await shots.first().click();
  await expect(viewer).toContainText("历史任务 #1");
  await expect(viewer.getByRole("button", { name: /安全/ })).toBeEnabled();
  await page.keyboard.press("1");
  await expect(viewer).toContainText("历史任务 #2");
  await expect(viewer.getByRole("button", { name: /看不清/ })).toBeEnabled();
  await page.keyboard.press("3");
  await expect(viewer).not.toBeVisible();
  await expect(shots).toHaveCount(0);
  expect(
    calls.filter((c) => c.path === "edit").map((c) => c.data.node),
  ).toEqual([guest, guest, host, host]);
  expect(sources[0].items.map((i) => i.label)).toEqual([
    "clear",
    "uncertain",
    "occupied",
  ]);
});
test("trash, selection warnings, restore, and exclude are consistent between files and dataset", async ({
  page,
}) => {
  const { shots, viewer, sources, areas, openPhotos } = await board(page);
  const original = structuredClone(sources[0].items[2]);
  const notices: string[] = [];
  page.on("dialog", async (d) => {
    notices.push(d.message());
    await d.accept();
  });
  await openPhotos();
  await page.locator(".dirs button").filter({ hasText: "A1 工作台" }).click();
  await expect(shots).toHaveCount(3);
  await shots.last().click();
  await viewer.getByRole("button", { name: "在数据集中打开" }).click();
  await expect(page).toHaveURL(/#dataset$/);
  await expect(viewer).toContainText("历史任务 #3");
  await viewer.getByText("移出数据集").click();
  await expect(shots).toHaveCount(3);
  expect(notices.pop()).toContain("不再参与标注和训练");
  await openPhotos();
  await page.locator(".dirs button").filter({ hasText: "A1 工作台" }).click();
  await expect(shots.last()).toContainText("已移出");
  await shots.last().click();
  await expect(viewer.getByText("在数据集中打开")).toHaveCount(0);
  await viewer.getByText("加入数据集").click();
  await expect(shots.last()).toContainText("危险");
  await page.getByText("选择本页").click();
  await page.getByRole("button", { name: "移入回收站", exact: true }).click();
  await expect(page.locator(".dirs button")).toHaveCount(1);
  expect(notices[0]).toMatch(/将 3 张照片.*其中 1 张已有标注.*30 天/);
  await areas.getByText("数据集").click();
  await expect(shots).toHaveCount(1);
  await openPhotos(true);
  await expect(shots).toHaveCount(3);
  await page.getByText("选择本页").click();
  await page.locator(".bulk").getByText("恢复").click();
  await expect(shots).toHaveCount(0);
  await areas.getByText("数据集").click();
  await expect(shots).toHaveCount(4);
  expect(sources[0].items[2].task).toEqual(original.task);
  expect(sources[0].items[2].history).toEqual(original.history);
  await shots.nth(2).click();
  await expect(viewer).toContainText("历史任务 #3");
  await viewer.getByText("删除", { exact: true }).click();
  await expect(shots).toHaveCount(3);
  expect(notices.at(-1)).toContain("其中 1 张已有标注");
  await openPhotos();
  await page.locator(".dirs button").filter({ hasText: "A1 工作台" }).click();
  await expect(shots).toHaveCount(2);
  await openPhotos(true);
  await expect(shots).toHaveCount(1);
  await shots.first().click();
  await viewer.getByText("永久删除").click();
  await expect(shots).toHaveCount(0);
  expect(notices.at(-1)).toContain("无法撤销");
  expect(sources[0].items).toHaveLength(2);
});
test("small screen, read failure and verified read-only offline photos", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 660 });
  const { shots, control, sources, viewer, openPhotos } = await board(page, {
    fail: true,
  });
  await expect(page.getByRole("alert")).toContainText("暂时无法读取照片");
  control.fail = false;
  Object.assign(sources[1], {
    status: "offline",
    online: false,
    writable: false,
    replica: true,
  });
  await page.getByLabel("刷新数据集").click();
  await expect(shots).toHaveCount(4);
  await expect(page.locator(".photos .warning")).toHaveCount(0);
  await expect(page.locator(".photos .summary")).not.toContainText("在线来源");
  await page.locator(".photos .health summary").click();
  await expect(page.locator(".photos .health")).toContainText("只读恢复点");
  await page.locator(".photos .health summary").click();
  await expect(page.locator(".photos")).toBeInViewport();
  expect(
    await page
      .locator(".photos")
      .evaluate((e) => e.scrollWidth - e.clientWidth),
  ).toBeLessThanOrEqual(1);
  await shots.last().click();
  await expect(viewer).toContainText("当前照片仅可查看");
  await expect(viewer.locator(".choices")).toHaveCount(0);
  await expect(viewer.getByText("删除", { exact: true })).toHaveCount(0);
  expect(
    await viewer.evaluate((e) => e.scrollWidth - e.clientWidth),
  ).toBeLessThanOrEqual(1);
  await page.keyboard.press("Escape");
  await openPhotos();
  await page.locator(".dirs button").last().click();
  expect(
    await page
      .locator(".photos")
      .evaluate((e) => e.scrollWidth - e.clientWidth),
  ).toBeLessThanOrEqual(1);
});
test("a local annotation can finish while another host's directory is still pending", async ({ page }) => {
  const { shots, sources, calls, viewer } = await board(page);
  await expect(shots).toHaveCount(4);
  const remote = sources[1];
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const queries: string[] = [];
  await page.route("**/manage/dataset/list", async (r) => {
    const { node } = r.request().postDataJSON();
    if (!node) return r.fulfill({ json: {
      sources: [sources[0], { ...remote, items: [], status: "pending", writable: false }],
      pending: [remote.node], refreshing: true,
    } });
    expect(r.request().headers()["x-lab-view"]).toBe("progress");
    queries.push(node);
    if (node === remote.node) await pending;
    return r.fulfill({ json: { source: sources.find((s) => s.node === node) } });
  });
  try {
    await page.reload();
    await expect(shots).toHaveCount(3);
    await shots.first().click();
    await expect(viewer.getByRole("button", { name: /安全/ })).toBeEnabled();
    await page.keyboard.press("1");
    await expect(viewer).toContainText("历史任务 #2");
    expect(queries).toEqual([remote.node, host]);
    expect(calls.filter((r) => r.path === "edit")).toHaveLength(1);
  } finally {
    release();
  }
  await expect(shots).toHaveCount(4);
  await expect(viewer).toContainText("历史任务 #2");
  expect(sources[0].items[0].label).toBe("clear");
});
test("a relay can keep the printer online without granting photo edits", async ({ page }) => {
  const { shots, viewer, calls, data } = await board(page);
  await expect(shots).toHaveCount(4);
  await page.getByLabel("筛选地点").selectOption("南宁");
  await shots.first().click();
  await expect(viewer.getByRole("button", { name: /安全/ })).toBeEnabled();
  const send = (via?: string) => page.evaluate((value) => {
    (window as any).studioStream.onmessage({ data: JSON.stringify(value) });
  }, { ...data, timestamp: ++data.timestamp, sharedNodes: [{ ...data.sharedNodes[0], via }] });
  await send("c".repeat(32));
  await expect(viewer).toContainText("当前照片仅可查看");
  await page.keyboard.press("1");
  await send();
  await expect(viewer).toContainText("当前照片仅可查看");
  await page.keyboard.press("1");
  expect(calls.filter((r) => r.path === "edit")).toEqual([]);
});
test("an edit denial closes the image without fetching another listing", async ({ page }) => {
  const { shots, viewer, calls } = await board(page);
  await expect(shots).toHaveCount(4);
  await shots.first().click();
  await expect(viewer.getByRole("button", { name: /安全/ })).toBeEnabled();
  const reads = calls.filter((r) => r.path === "list").length;
  await page.route("**/manage/dataset/edit", (r) => r.fulfill({ status: 403 }));
  await page.keyboard.press("1");
  await expect(viewer).not.toBeVisible();
  await expect(page.getByRole("alert")).toContainText("当前连接无权访问数据集");
  await expect(shots).toHaveCount(0);
  expect(calls.filter((r) => r.path === "list")).toHaveLength(reads);
});
test("slow thumbnails leave room for the selected image and cancel queued reads", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { shots, calls, viewer } = await board(page, { rows: 48 });
  await expect(shots).toHaveCount(24);
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  let requests = 0;
  await page.route("**/manage/dataset/thumb", async (r) => {
    requests++;
    await pending;
    await r.fallback();
  });
  try {
    await page.reload();
    await expect(shots).toHaveCount(24);
    await shots.first().scrollIntoViewIfNeeded();
    await expect.poll(() => requests).toBe(2);
    await shots.first().click();
    await expect(viewer.locator("img").first()).toBeVisible();
    expect(calls.some((c) => c.path === "image")).toBeTruthy();
    expect(requests).toBe(2);
    await page.keyboard.press("Escape");
    await page.evaluate(() => { location.hash = "files"; });
    await expect(shots).toHaveCount(0);
  } finally {
    release();
  }
  await expect(page.getByRole("heading", { name: "文件", exact: true })).toBeVisible();
  expect(requests).toBe(2);
});
test("export respects selection ranges above 100 and only uses versioned IDs", async ({
  page,
}) => {
  const { calls, shots } = await board(page, { rows: 102 });
  await expect(shots).toHaveCount(24);
  await page.getByLabel("导出范围").selectOption("1");
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "导出", exact: true }).click();
  expect((await download).suggestedFilename()).toBe("bed-samples.zip");
  expect(calls.find((q) => q.path === "export")?.data).toEqual({
    files: false,
    selection: [101, 102].map((n) => ({
      id: row(n).id,
      revision: 1,
      node: host,
    })),
  });
});
test("read-only dashboard does not list or retrieve any photos", async ({
  page,
}) => {
  const { calls, nav } = await board(page, { manager: false });
  await expect(page.getByText("暂无权限查看工作室数据集")).toBeVisible();
  await expect(nav.getByText("数据集")).toHaveCount(0);
  expect(calls).toHaveLength(0);
});

function aiScenario() {
  const version = "cafefeed".repeat(8);
  const other = "beed1234".repeat(8);
  const camera = "1".repeat(64);
  const metrics = {
    total: 40,
    groups: 16,
    validationGroups: 4,
    occupiedGroups: 4,
    train: 24,
    trainOccupied: 12,
    validation: 8,
    occupied: 4,
    falseClear: 0,
    uncertain: 1,
    correct: 7,
    clearHits: 3,
    linkedByTime: 4,
    dark: 2,
    flat: 1,
    similar: 2,
    conflicts: 0,
    ungrouped: 1,
    unlabeled: 2,
  };
  const status = {
    cameras: [
      {
        device: "a1",
        camera,
        name: "A1 工作台",
        clear: 18,
        occupied: 20,
        active: version,
        previous: other,
        versions: [
          { version, created: 1797300000, metrics, clearAllowed: true },
          {
            version: other,
            created: 1797210000,
            metrics: { ...metrics, correct: 6, falseClear: 1 },
            clearAllowed: false,
          },
        ],
      },
    ],
    enabled: true,
    workers: [
      {
        node: guest,
        name: "设计工作站",
        capability: "bed-train",
        transport: "lan",
        busy: false,
      },
      {
        node: guest,
        name: "设计工作站",
        capability: "bed-infer",
        transport: "lan",
        busy: false,
      },
    ],
    jobs: [] as Record<string, unknown>[],
  };
  return { status, version, other, camera };
}

test("training status, validation guard, delivering and explicitly rolling a camera back stay separate from manual labels", async ({
  page,
}) => {
  const { status, version, other, camera } = aiScenario();
  const operations: string[] = [];
  await page.route("**/manage/bed-ai", async (r) => {
    const req = r.request();
    if (req.method() === "GET") return r.fulfill({ json: status });
    const data = req.postDataJSON();
    expect(data.camera).toBe(camera);
    operations.push(data.action);
    if (data.action === "train") {
      expect(data.target).toBeNull();
      expect(data.id).toMatch(/^[a-f0-9]{32}$/);
      status.jobs = [
        {
          id: data.id,
          action: "train",
          phase: "training",
          worker: "设计工作站",
          camera,
          progress: 56,
        },
      ];
    } else if (data.action === "distribute") {
      expect(data.version).toBe(other);
      expect(data.target).toBe(guest);
      status.jobs = [
        {
          id: data.id,
          action: "distribute",
          phase: "ready",
          worker: "设计工作站",
          camera,
          progress: 100,
        },
      ];
    } else if (data.action === "rollback") {
      expect(data.expected).toBe(version);
      expect(data.version).toBe(other);
      Object.assign(status.cameras[0], { active: other, previous: version });
    } else if (data.action === "predict") {
      return r.fulfill({
        json: {
          prediction: {
            version: other,
            reason: "match",
            label: "clear",
            strength: 96,
          },
        },
      });
    } else throw Error(data.action);
    return r.fulfill({ json: { ok: true } });
  });
  const { shots, viewer, calls } = await board(page, { models: true });
  const panel = page.locator(".models");
  await panel.getByRole("button", { name: /清床辅助判断/ }).click();
  await expect(panel).toContainText("0 / 4");
  await panel.getByRole("button", { name: "开始训练" }).click();
  await expect(panel.getByRole("progressbar")).toHaveAttribute("value", "56");
  await expect(panel.getByRole("button", { name: "开始训练" })).toBeDisabled();
  status.jobs[0].phase = "ready";
  await expect(panel).toContainText("训练完成");
  await page.getByLabel("模型版本", { exact: true }).selectOption(other);
  await expect(panel).toContainText("验证未通过");
  await expect(panel).toContainText("1 / 4");
  await panel.getByText("查看验证与样本明细").click();
  await expect(panel).toContainText(/训练集有空板\s*12\s*张、有物品\s*12\s*张/);
  await expect(panel).toContainText(/验证集有空板\s*4\s*张、有物品\s*4\s*张/);
  await expect(panel).toContainText("至少 3 组任务有物品");
  await panel.getByText("查看验证与样本明细").click();
  await panel.getByRole("button", { name: "发送版本" }).click();
  await expect(panel).toContainText("接收主机已保存");
  expect(status.cameras[0].active).toBe(version);
  await panel.getByRole("button", { name: /回滚到/ }).click();
  await expect(panel).toContainText("已回滚到所选版本");
  await shots.nth(2).click();
  await expect(viewer).toContainText("与标注不同，请复核");
  await page.keyboard.press("Escape");
  await shots.last().click();
  await expect(viewer).toBeVisible();
  await expect(viewer.locator(".suggestion")).toHaveCount(0);
  expect(operations).toEqual(["train", "distribute", "rollback", "predict"]);
  expect(calls.some((c) => c.path === "edit")).toBeFalsy();
});

test("empty and error states still leave photos available on a narrow screen", async ({
  page,
}) => {
  const { status } = aiScenario();
  status.cameras[0].versions = [];
  status.workers = [];
  let fail = false;
  await page.setViewportSize({ width: 380, height: 820 });
  await page.route("**/manage/bed-ai", (r) =>
    fail ? r.fulfill({ status: 500 }) : r.fulfill({ json: status }),
  );
  const { shots } = await board(page, { models: true });
  const panel = page.locator(".models");
  await panel.getByRole("button", { name: /清床辅助判断/ }).click();
  await expect(panel).toContainText("暂无可用训练主机");
  await expect(panel).toContainText("还没有模型");
  expect(
    await panel.evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
  ).toBeTruthy();
  fail = true;
  await page.getByRole("button", { name: "刷新模型状态" }).click();
  await expect(panel.getByRole("alert")).toBeVisible();
  await expect(shots).toHaveCount(4);
});
test("dataset is a files tab, including direct links", async ({ page }) => {
  const { nav, areas, shots } = await board(page);
  await expect(nav.getByText("数据集")).toHaveCount(0);
  await expect(nav.locator('[aria-current="page"]')).toHaveText("文件");
  await areas.getByText("回收站").click();
  await expect(areas.locator('[aria-current="page"]')).toHaveText("回收站");
  await areas.getByText("工作室文件").click();
  await areas.getByText("数据集").click();
  await expect(shots).toHaveCount(4);
  await expect(areas.locator('[aria-current="page"]')).toHaveText("数据集");
});

test("cached photo metadata cannot request images, edit, or survive an access denial", async ({
  page,
}) => {
  const { shots, calls } = await board(page);
  await expect(shots).toHaveCount(4);
  await expect(page.locator(".gallery img")).toHaveCount(4);
  await page.evaluate(() => {
    location.hash = "files";
  });
  await expect(
    page.getByRole("heading", { name: "文件", exact: true }),
  ).toBeVisible();
  await expect(shots).toHaveCount(0);
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/manage/dataset/list", async (r) => {
    await delayed;
    await r.fulfill({ status: 403 });
  });
  const start = calls.length;
  await page.evaluate(() => {
    location.hash = "dataset";
  });
  try {
    await expect(shots).toHaveCount(4);
    await expect(shots.first()).toBeDisabled();
    await expect(page.locator(".gallery img")).toHaveCount(0);
    await expect(page.getByRole("button", {name:/^照片同步详情/})).toHaveCount(0);
    expect(
      calls.slice(start).filter((r) => /edit|image|thumb|export/.test(r.path)),
    ).toEqual([]);
  } finally {
    release();
  }
  await expect(shots).toHaveCount(0);
  await expect(page.getByRole("alert")).toContainText("无法访问照片，请检查权限");
});
