import { readFileSync } from "node:fs";
import { test, expect, type Page } from "@playwright/test";
import type { Organization } from "../src/fileFolders";
import type { PrintFile } from "../src/fileLibrary";

const base = {
  device: "a1",
  printer: "Bambu Lab A1",
  filename: "底座.gcode.3mf",
  task: "工作室底座",
  plate: 2,
  at: 1760000000,
};
const old = { ...base, kind: "archive" as const, record: 705, open: false };
const queue = {
  ...base,
  kind: "queue" as const,
  record: null,
  entry: 92,
  position: 1,
  task: "测试排队",
  source: "mcp" as const,
  original: "测试排队.3mf",
  filename: "测试排队-cafe3434.gcode.3mf",
};
const staged = {
  kind: "staged" as const,
  device: "x2d",
  printer: "Bambu Lab X2D",
  source: "web" as const,
  filename: "暂存-87654321.gcode.3mf",
  original: "待确认样品.3mf",
  at: 1759999900,
  plates: [2, 3],
  expires: 1760000800,
};
const sample: PrintFile[] = [
  {
    sha256: "a".repeat(64),
    size: 1024 ** 2,
    uses: [
      old,
      { ...old, plate: 1, record: 2, task: "第一版" },
      { ...base, kind: "queue", record: 705, entry: 94, position: 2 },
    ],
  },
  { sha256: "b".repeat(64), size: 1024 ** 2, uses: [queue] },
  { sha256: "c".repeat(64), size: 1024 ** 2, uses: [staged] },
];
async function openFiles(
  page: Page,
  {
    items = sample,
    manage = true,
    fail = false,
    cache = undefined as
      { used: number; limitMiB: number; originals: number } | undefined,
    organization = undefined as Organization | undefined,
  } = {},
) {
  const data = await (await page.request.get("/api/v1/overview")).json();
  data.demo = false;
  Object.assign(data.devices[0], {
    canReprint: true,
    printQueue: {
      revision: 94,
      items: [
        { id: 92, record: null, task: queue.task, plate: 2, seconds: 500 },
        { id: 94, record: 705, task: old.task, plate: 2, seconds: 500 },
      ],
    },
  });
  const requests: string[] = [];
  await page.addInitScript(() =>
    Object.assign(window, { EventSource: class {} }),
  );
  await page.route("**/api/v1/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    requests.push(path);
    if (path.endsWith("/overview")) return route.fulfill({ json: data });
    if (path.endsWith("/access")) return route.fulfill({ json: { manage } });
    if (path.endsWith("/files"))
      return fail
        ? route.fulfill({ status: 503 })
        : route.fulfill({ json: { items, organization, cache } });
    if (path.endsWith("/cover")) return route.fulfill({ status: 404 });
    if (path.endsWith("/archive") || path.endsWith("/queue/92"))
      return route.fulfill({
        json: {
          filename: path.endsWith("92") ? queue.filename : base.filename,
          size: 8192,
          cover: false,
          plate: path.includes("/2/") ? 1 : 2,
          grams: 6,
          paths: false,
          top: false,
        },
      });
    if (path.endsWith("/print-history/705"))
      return route.fulfill({
        json: {
          id: 705,
          device: "a1",
          printer: "Bambu Lab A1",
          first: 1760000000,
          ended: 1760000222,
          state: "FINISH",
          progress: 100,
          task: old.task,
          layer: 8,
          layers: 8,
          archived: true,
          slice: old,
        },
      });
    return route.continue();
  });
  await page.route("**/manage/**", (route) => {
    requests.push(
      route.request().method() + " " + new URL(route.request().url()).pathname,
    );
    return route.abort();
  });
  await page.goto("/#files");
  await expect(
    page.getByRole("heading", { name: "文件", exact: true }),
  ).toBeVisible();
  return requests;
}

test("files is a primary page; filter by queue, device, hidden task name and SHA", async ({
  page,
}) => {
  const requests = await openFiles(page);
  await expect(page).toHaveTitle(/文件$/);
  const navigation = page.getByRole("navigation", { name: "主导航" });
  const button = navigation.getByRole("button", { name: "文件", exact: true });
  await expect(button).toHaveAttribute("aria-current", "page");
  const tiles = page.locator(".file-grid .file");
  await expect(tiles).toHaveCount(3);
  await expect(page.locator(".title")).toContainText("3 个文件 · 3 MB");
  const filters = page.getByRole("group", { name: "筛选文件" });
  await expect(filters.getByRole("button")).toHaveText(["全部", "排队中"]);
  await filters.getByRole("button", { name: "排队中" }).click();
  await expect(tiles).toHaveCount(2);
  await expect(tiles.filter({ hasText: "测试排队" })).toHaveCount(1);
  await filters.getByRole("button", { name: "全部" }).click();
  await expect(tiles).toHaveCount(3);
  await filters.getByRole("button", { name: "排队中" }).click();
  await page.getByLabel("筛选设备").selectOption("x2d");
  await expect(page.getByText("没有符合条件的文件")).toBeVisible();
  await page.getByRole("button", { name: "清除筛选" }).click();
  const search = page.getByRole("searchbox");
  await search.fill("第一版");
  await expect(tiles).toHaveCount(1);
  await expect(tiles).toContainText("底座");
  await search.fill("BBBBBBBBB");
  await expect(tiles).toContainText("测试排队");
  await search.fill("X2D");
  await expect(tiles).toContainText("待确认样品");
  await tiles.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("已识别 2 个打印盘");
  await expect(dialog).toContainText("网页上传");
  await expect(dialog.getByRole("link")).toHaveCount(0);
  await expect(dialog.locator(".job")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(tiles).toBeFocused();
  expect(
    requests.some((p) => p.includes("POST ") || p.includes("/job/")),
  ).toBeFalsy();
  await navigation.getByRole("button", { name: "总览", exact: true }).click();
  await expect(page.locator(".gantt")).toBeVisible();
  await button.click();
  await expect(page).toHaveURL(/#files$/);
  await expect(tiles).toHaveCount(3);
});

test("file detail keeps every plate, routes to the exact task and respects read-only access", async ({
  page,
}) => {
  const requests = await openFiles(page, {
    manage: false,
    items: sample.slice(0, 2),
  });
  const tile = page.locator(".file").filter({ hasText: "底座" });
  await tile.click();
  const file = page.getByRole("dialog", { name: /文件详情/ });
  await expect(file.getByRole("link", { name: "下载原文件" })).toHaveAttribute(
    "href",
    "/api/v1/print-history/705/archive/download",
  );
  await expect(
    file.getByRole("group", { name: "关联任务" }).getByRole("button"),
  ).toHaveCount(3);
  await expect(file.locator(".job")).toContainText("第 2 盘");
  await file.getByLabel("预览打印盘").selectOption("1");
  await expect(file.locator(".job")).toContainText("第 1 盘");
  await file
    .getByRole("button", { name: /工作室底座/ })
    .first()
    .click();
  const history = page.getByRole("dialog", { name: /历史任务详情/ });
  await expect(history).toContainText("8 / 8 层");
  await expect(history.getByRole("button", { name: "重新打印" })).toHaveCount(
    0,
  );
  await page.keyboard.press("Escape");
  await expect(file).toBeVisible();
  await expect(file.locator(".job")).toContainText("第 1 盘");
  await file.getByRole("button", { name: /排队第 2 项/ }).click();
  await expect(
    page.getByRole("dialog", { name: /排队任务详情/ }),
  ).toContainText("第 2 / 2 项");
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  await page.locator(".file").filter({ hasText: "测试排队" }).click();
  await expect(file.locator(".job")).toContainText(queue.filename);
  await expect(file.getByRole("link")).toHaveCount(0);
  expect(requests).toContain("/api/v1/devices/a1/queue/92");
  expect(requests).toContain("/api/v1/print-history/705");
  expect(
    requests.some((p) => p.includes("POST ") || p.includes("/job/")),
  ).toBeFalsy();
});

test("refresh handles errors, an empty store, missing previews and removals", async ({
  page,
}) => {
  await openFiles(page, { fail: true });
  await expect(page.getByRole("alert")).toContainText("暂时无法读取文件列表");
  let items: PrintFile[] = [];
  await page.route("**/api/v1/files", (r) => r.fulfill({ json: { items } }));
  await page.getByRole("button", { name: "重试" }).click();
  await expect(page.getByText("暂无文件")).toBeVisible();
  items = Array.from({ length: 30 }, (_, n) => ({
    sha256: n.toString(16).padStart(64, "0"),
    size: 512,
    uses: [{ ...queue, entry: n + 1 }],
  }));
  const refresh = page.getByRole("button", { name: "刷新文件" });
  await refresh.click();
  await expect(page.locator(".file")).toHaveCount(24);
  await expect(page.locator(".file .picture > svg").first()).toBeVisible();
  await page.getByRole("button", { name: "加载更多文件" }).click();
  await expect(page.locator(".file")).toHaveCount(30);
  await page.locator(".file").first().click();
  await expect(page.getByRole("dialog")).toBeVisible();
  items = [];
  await page.evaluate(() =>
    document.dispatchEvent(new Event("visibilitychange")),
  );
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByText("暂无文件")).toBeVisible();
});
test("mobile and desktop retain accessible actions and never overflow with long names", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ colorScheme: "dark" });
  const entry = {
    ...old,
    filename: "Long-".repeat(40) + ".gcode.3mf",
    task: "T".repeat(220),
    printer: "实验室".repeat(15),
  };
  await openFiles(page, { items: [{ ...sample[0], uses: [entry] }] });
  await page.getByRole("button", { name: "返回总览", exact: true }).click();
  await page.getByRole("button", { name: "设备导航" }).click();
  await page.getByRole("button", { name: "文件", exact: true }).click();
  await expect(page.locator(".file")).toHaveCount(1);
  for (const width of [320, 375, 490, 741, 961, 1237]) {
    await page.setViewportSize({ width, height: 810 });
    await expect(page.locator(".file")).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBe(width);
    await page.locator(".file").click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText(entry.filename);
    expect(
      await dialog.evaluate((el) => el.scrollWidth - el.clientWidth),
    ).toBeLessThanOrEqual(1);
    expect(
      await dialog
        .locator(".body")
        .evaluate((el) => el.scrollWidth - el.clientWidth),
    ).toBeLessThanOrEqual(1);
    await dialog.getByRole("button", { name: "关闭", exact: true }).click();
    await expect(page).toHaveURL(/#files$/);
  }
});

const dual = {
  model: "Bambu Lab X2D",
  nozzles: [1, 2].map((number) => ({
    number,
    diameter: 0.4,
    material: "硬化钢",
  })),
  bed: "纹理 PEI 打印板",
  layerHeight: 0.16,
  firstLayerHeight: 0.2,
  layers: 18,
  height: 2.92,
  seconds: 1620,
  grams: 8.1,
  density: 0,
  support: true,
  primeTower: false,
  brim: "outer_only",
  filaments: [
    {
      id: 1,
      nozzle: 2,
      profile: "GFA00",
      type: "PLA",
      materialName: "PLA Basic",
      color: "FF9016",
      colorName: "南瓜橙",
      colorNumber: "10301",
      grams: 7,
      meters: 2.3,
      object: true,
      firstNozzleTemperature: 225,
      nozzleTemperature: 220,
      bedTemperature: 55,
    },
    {
      id: 3,
      nozzle: 1,
      profile: "GFS05",
      materialName: "Support for PLA/PETG",
      type: "PLA-S",
      projectType: "PLA",
      support: true,
      color: "FFFFFF",
      grams: 1.1,
    },
  ],
};
const single = {
  model: "Bambu Lab A1",
  nozzles: [{ number: 1, diameter: 0.2, material: "不锈钢" }],
  filaments: [{ id: 2, color: "123456", nozzle: 1, grams: 6 }],
  grams: 6,
};

test("file cards and detail show slice settings for the selected plate, not live slots", async ({
  page,
}) => {
  const requests = await openFiles(page, {
    items: [{ ...sample[0], slices: { 1: single, 2: dual } }, sample[1]],
  });
  const search = page.getByRole("searchbox");
  const tile = page.locator(".file-grid .file");
  for (const key of [
    "GFS05",
    "南瓜橙",
    "10301",
    "#ff9016",
    "硬化钢",
    "Support for PLA/PETG",
  ]) {
    await search.fill(key);
    await expect(tile).toHaveCount(1);
    await expect(tile).toContainText("Bambu Lab X2D");
  }
  await expect(tile.locator(".nozzle")).toHaveText("0.4 mm × 2 · 硬化钢");
  await expect(tile.locator(".estimates")).toContainText("27 分钟");
  await expect(tile.locator(".estimates")).toContainText("8.1 g");
  await expect(tile.locator(".swatch")).toHaveCount(2);
  await expect(tile.locator(".swatch").first()).toHaveAttribute(
    "title",
    /南瓜橙 · PLA Basic · 喷嘴 2 · 7 g/,
  );
  await tile.click();
  const file = page.getByRole("dialog", { name: /文件详情/ });
  const select = file.getByLabel("预览打印盘");
  const spec = file.getByRole("region", { name: "切片参数" });
  await expect(select).toHaveValue("2");
  await expect(spec.locator(".material .number")).toHaveText([
    "喷嘴 2",
    "喷嘴 1",
  ]);
  await expect(spec.locator(".material").first()).toContainText(
    "喷嘴首层 225°C，其余 220°C",
  );
  await expect(spec.locator(".material").last()).toContainText(
    "本盘为 PLA-S，无法通过重打校验",
  );
  await expect(spec.locator(".usage")).toHaveText(["模型", "支撑"]);
  for (const value of [
    "纹理 PEI 打印板",
    "0.16 mm",
    "0.2 mm",
    "18 层",
    "2.92 mm",
    "0%",
    "开启",
    "关闭",
    "仅外侧",
  ])
    await expect(spec).toContainText(value);
  await file.getByLabel("全屏预览").click();
  const b = await file.locator(".job.large").boundingBox();
  expect(b?.width).toBeGreaterThan(page.viewportSize()!.width - 4);
  expect(b?.height).toBeGreaterThan(page.viewportSize()!.height - 4);
  await page.keyboard.press("Escape");
  await expect(file.locator(".job.large")).toHaveCount(0);
  await expect(spec).toBeVisible();
  await select.selectOption("1");
  await expect(spec).toContainText("不锈钢");
  await expect(spec).toContainText("#123456");
  await expect(spec).not.toContainText("PLA-S");
  await expect(file.locator(".material")).toHaveCount(1);
  await expect
    .poll(() => requests)
    .toContain("/api/v1/print-history/2/archive");
  await page.keyboard.press("Escape");
  await search.fill("不锈钢");
  await expect(tile.locator(".nozzle")).toHaveText("0.2 mm · 不锈钢");
  await tile.click();
  await expect(select).toHaveValue("1");
  expect(requests.some((p) => p.includes("POST ") || p.includes("/job/"))).toBe(
    false,
  );
});

test("staged multi-plate search opens the matched plate, including all materials on mobile", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await page.emulateMedia({ colorScheme: "dark" });
  const other = {
    ...dual,
    printProfile: "Standard".repeat(15),
    filaments: [
      ...dual.filaments,
      ...Array.from({ length: 4 }, (_, i) => ({ id: i + 4, type: "PETG" })),
    ],
  };
  const requests = await openFiles(page, {
    items: [{ ...sample[2], slices: { 2: single, 3: other } }],
  });
  await page.getByRole("searchbox").fill("gfs05");
  const tile = page.locator(".file-grid .file");
  await expect(tile.locator(".swatch")).toHaveCount(4);
  await expect(tile.locator(".extra")).toHaveText("+2");
  await tile.click();
  const file = page.getByRole("dialog", { name: /文件详情/ });
  const select = file.getByLabel("预览打印盘");
  await expect(select).toHaveValue("3");
  await expect(file.locator(".material")).toHaveCount(6);
  await expect(file.locator(".material").last()).toContainText("颜色未知");
  await expect(file.locator(".job")).toHaveCount(0);
  expect(
    await file.evaluate((el) =>
      [el, ...el.querySelectorAll(".body,.slice,.material")].every(
        (n) => n.scrollWidth <= n.clientWidth + 1,
      ),
    ),
  ).toBe(true);
  await select.selectOption("2");
  await expect(file.locator(".material")).toHaveCount(1);
  await expect(file.locator(".slice")).toContainText("不锈钢");
  expect(
    requests.some(
      (p) =>
        p.includes("/archive") || p.includes("/queue/") || p.includes("POST "),
    ),
  ).toBe(false);
});

test("staged plates never borrow an archived thumbnail or settings from another plate with the same SHA", async ({
  page,
}) => {
  const requests = await openFiles(page, {
    items: [
      { ...sample[0], uses: [old, staged], slices: { 2: single, 3: dual } },
    ],
  });
  const tile = page.locator(".file-grid .file");
  await tile.click();
  const file = page.getByRole("dialog", { name: /文件详情/ });
  const select = file.getByLabel("预览打印盘");
  await expect(select).toHaveValue("2");
  await expect(file.locator(".job")).toBeVisible();
  await select.selectOption("3");
  await expect(file.locator(".job")).toHaveCount(0);
  await expect(file.locator(".slice")).toContainText("Support for PLA/PETG");
  await expect(file.locator(".staged")).toContainText("本盘入队或归档后可预览");
  await page.keyboard.press("Escape");
  await page.getByRole("searchbox").fill("GFS05");
  await expect(tile).toContainText("暂存中");
  await expect(tile.locator(".picture img")).toHaveCount(0);
  await tile.click();
  await expect(select).toHaveValue("3");
  await expect(file.locator(".job")).toHaveCount(0);
  expect(requests.some((p) => p.includes("POST "))).toBe(false);
});

test("organize files by content, navigate nested folders, move to root and keep files after deleting a folder", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 810 });
  const organization: Organization = {
    revision: 0,
    folders: [],
    placements: {},
  };
  const requests = await openFiles(page, { organization });
  const files = page.locator(".file-grid .file");
  const dialog = page.getByRole("dialog");
  const click = (name: string) =>
    page.getByRole("button", { name, exact: true }).click();
  await page.route("**/manage/files/folders", async (r) => {
    expect(r.request().headers()["x-labtender"]).toBe("manage");
    const body = r.request().postDataJSON();
    expect(body.revision).toBe(organization.revision);
    const { id, name, parent } = body;
    organization.revision++;
    switch (body.action) {
      case "create":
        organization.folders.push({ id: organization.revision, name, parent });
        break;
      case "edit":
        Object.assign(
          organization.folders.find((f) => f.id === id)!,
          { name, parent },
        );
        break;
      case "move":
        for (const key of body.files) organization.placements[key] = parent;
        break;
      case "remove":
        organization.folders = organization.folders.filter((f) => f.id !== id);
        for (const [k, v] of Object.entries(organization.placements))
          if (v === id) delete organization.placements[k];
        break;
      default:
        throw Error("unexpected operation");
    }
    await r.fulfill({ json: organization });
  });
  async function create(name: string) {
    await click("新建文件夹");
    await dialog.getByLabel("文件夹名称").fill(name);
    await click("创建");
    await expect(dialog).toHaveCount(0);
  }
  await create("样件");
  await page.locator(".folder-open").filter({ hasText: "样件" }).click();
  await expect(files).toHaveCount(0);
  await create("第一版");
  expect(organization.folders[1].parent).toBe(1);
  await page
    .getByRole("navigation", { name: "文件夹路径" })
    .getByRole("button", { name: "工作室文件", exact: true })
    .click();
  await click("选择文件");
  await files.nth(0).click();
  await files.nth(1).click();
  await click("移动到");
  await dialog.getByRole("radio", { name: "样件 / 第一版" }).check();
  await click("移动");
  await expect(dialog).toHaveCount(0);
  expect(organization.placements).toEqual({
    [sample[0].sha256]: 2,
    [sample[1].sha256]: 2,
  });
  await expect(files).toHaveCount(1);
  await page.locator(".folder-open").filter({ hasText: "样件" }).click();
  await click("编辑文件夹 第一版");
  await dialog.getByLabel("文件夹名称").fill("归档");
  await dialog.getByLabel("上级文件夹").selectOption("0");
  await click("保存");
  await expect(dialog).toHaveCount(0);
  await page
    .getByRole("navigation", { name: "文件夹路径" })
    .getByRole("button", { name: "工作室文件", exact: true })
    .click();
  await page.locator(".folder-open").filter({ hasText: "归档" }).click();
  await expect(files).toHaveCount(2);
  await click("选择文件");
  await files.first().click();
  await click("移动到");
  await dialog.getByRole("radio", { name: "工作室文件" }).check();
  await click("移动");
  await expect(files).toHaveCount(1);
  await page
    .getByRole("navigation", { name: "文件夹路径" })
    .getByRole("button", { name: "工作室文件", exact: true })
    .click();
  await click("编辑文件夹 归档");
  await click("删除");
  await expect(dialog).toContainText("原文件和打印任务都会保留");
  await click("确认删除");
  await expect(dialog).toHaveCount(0);
  await expect(
    page.locator(".folder-open").filter({ hasText: "未归类" }),
  ).toHaveCount(0);
  await expect(files).toHaveCount(3);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    390,
  );
  expect(requests.filter((q) => q.startsWith("POST"))).toEqual([]);
});

test("folder changes reject stale revisions and never expose organization to read-only clients", async ({
  page,
}) => {
  const organization: Organization = {
    revision: 0,
    folders: [],
    placements: {},
  };
  await openFiles(page, { organization });
  await page.route("**/manage/files/folders", (r) => {
    organization.folders.push({ id: 1, name: "另一个窗口", parent: 0 });
    organization.revision = 1;
    return r.fulfill({ status: 409 });
  });
  await page.getByRole("button", { name: "新建文件夹" }).click();
  await page.getByLabel("文件夹名称").fill("重复");
  await page.getByRole("button", { name: "创建", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("文件夹已更新");
  await page.keyboard.press("Escape");
  await expect(page.locator(".folder-open").first()).toContainText(
    "另一个窗口",
  );
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: false } }),
  );
  await page.reload();
  await expect(page.locator(".file-grid .file")).toHaveCount(3);
  await expect(page.getByText("另一个窗口")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "选择文件" })).toHaveCount(0);
});

test("manager can download queue-only and live staged originals, expired files never save JSON", async ({
  page,
}) => {
  const items = structuredClone(sample);
  items[2].uses = [{ ...staged, downloadable: true }];
  await openFiles(page, { items });
  await page.route("**/manage/files/library/**", (r) =>
    r.fulfill({
      json: {
        filename: staged.original,
        plate: 2,
        size: items[2].size,
        paths: false,
        cover: false,
        top: false,
      },
    }),
  );
  const bytes = Buffer.from("PK-test-file");
  let expired = false;
  await page.route("**/manage/files/**/download", (r) =>
    expired
      ? r.fulfill({ status: 404, json: { detail: "expired" } })
      : r.fulfill({
          headers: {
            "content-disposition":
              "attachment; filename*=UTF-8''" +
              encodeURIComponent("原始切片.3mf"),
          },
          contentType: "application/octet-stream",
          body: bytes,
        }),
  );
  const files = page.locator(".file-grid .file");
  const link = page.getByRole("link", { name: "下载原文件" });
  const events: string[] = [];
  page.on("download", (d) => events.push(d.suggestedFilename()));
  for (const [index, path] of [
    [1, "queue/a1/92"],
    [2, "staged/" + items[2].sha256],
  ] as const) {
    await files.nth(index).click();
    await expect(link).toHaveAttribute(
      "href",
      "/manage/files/" + path + "/download",
    );
    const pending = page.waitForEvent("download");
    await link.click();
    const download = await pending;
    expect(download.suggestedFilename()).toBe("原始切片.3mf");
    expect(
      await (await import("node:fs/promises")).readFile(await download.path()),
    ).toEqual(bytes);
    await page.keyboard.press("Escape");
  }
  expired = true;
  await files.nth(2).click();
  await link.click();
  await expect(page.getByRole("alert")).toContainText("过期");
  expect(events).toHaveLength(2);
});

test("create a destination while moving on a narrow screen and search by folder path", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 700 });
  const organization: Organization = {
    revision: 0,
    folders: [],
    placements: {},
  };
  await openFiles(page, { organization });
  await page.route("**/manage/files/folders", (r) => {
    const data = r.request().postDataJSON();
    if (!organization.revision) {
      expect(data).toEqual({
        revision: 0,
        action: "create",
        name: "五色",
        parent: 0,
      });
      organization.folders.push({ id: 1, name: "五色", parent: 0 });
    } else {
      expect(data).toEqual({
        revision: 1,
        action: "move",
        files: [sample[0].sha256],
        parent: 1,
      });
      organization.placements[sample[0].sha256] = 1;
    }
    organization.revision++;
    return r.fulfill({ json: organization });
  });
  await page.getByRole("button", { name: "选择文件", exact: true }).click();
  const tiles = page.locator(".file-grid .file");
  await tiles.first().click();
  await page.getByRole("button", { name: "移动到", exact: true }).click();
  const modal = page.getByRole("dialog");
  expect(
    await modal.evaluate((e) => e.scrollWidth <= e.clientWidth),
  ).toBeTruthy();
  await modal.getByRole("button", { name: "新建文件夹" }).click();
  await modal.getByLabel("文件夹名称").fill("五色");
  await modal.getByRole("button", { name: "创建", exact: true }).click();
  await expect(modal.getByRole("radio", { name: "五色" })).toBeChecked();
  await modal.getByRole("button", { name: "移动", exact: true }).click();
  await expect(modal).toHaveCount(0);
  await page.getByRole("searchbox").fill("五色");
  await expect(tiles).toHaveCount(1);
  await expect(tiles).toContainText("底座");
});

test("cached previews remain visible offline, but only a verified original can create a task", async ({
  page,
}) => {
  const use = {
    ...base,
    kind: "cached" as const,
    device: "@" + "b".repeat(32) + ":a1",
    printer: "A1 · Studio-West",
  };
  const items: PrintFile[] = [
    {
      sha256: "a".repeat(64),
      size: 300000,
      uses: [use],
      cachedParts: { 2: ["cover"] },
    },
    {
      sha256: "b".repeat(64),
      size: 500000,
      uses: [{ ...use, filename: "灯罩.gcode.3mf" }],
      cachedOriginal: true,
    },
  ];
  const requests = await openFiles(page, {
    items,
    cache: { used: 1024 ** 2 * 12, limitMiB: 2048, originals: 1 },
  });
  const posts: unknown[] = [];
  await page.route("**/manage/files/library/**", (r) =>
    r.fulfill({
      json: {
        filename: base.filename,
        size: 300000,
        plate: 2,
        paths: false,
        top: false,
        cover: false,
        cachedOnly: true,
      },
    }),
  );
  await page.route("**/manage/files/stage", (r) => {
    posts.push(r.request().postDataJSON());
    return r.fulfill({
      json: {
        sha256: "c".repeat(64),
        plates: [2],
        model: "A1",
        upload: "stub",
      },
    });
  });
  await page.route("**/manage/files/cache", (r) => {
    posts.push(r.request().postDataJSON());
    return r.fulfill({ json: {} });
  });
  await page.route("**/manage/files/storage", (r) =>
    r.fulfill({
      json: {
        archive: { count: 39, used: 88497256 },
        photos: null,
        cache: { used: 1024 ** 2 * 12, limitMiB: 2048, originals: 1, count: 3 },
        queue: { count: 0, used: 0 },
        disk: { total: 4 * 1024 ** 3, free: 1024 ** 3 },
      },
    }),
  );
  const storage = page.getByRole("button", { name: "存储管理", exact: true });
  await expect(storage).toHaveCSS("border-radius", "999px");
  await storage.click();
  const modal = page.getByRole("dialog", { name: "存储管理" });
  await expect(modal).toContainText("12 MB / 2 GiB");
  await expect(
    modal.locator(".record").filter({ hasText: "本机归档" }),
  ).toContainText("39 个原件");
  await expect(
    modal.locator(".record").filter({ hasText: "清床照片" }),
  ).toContainText("未知");
  await expect(
    modal.locator(".record").filter({ hasText: "仅队列持有" }),
  ).toContainText("0 B");
  await modal.getByRole("spinbutton").fill("8");
  await expect(modal.locator(".warn")).toBeVisible();
  await modal.getByRole("button", { name: "保存", exact: true }).click();
  await expect(modal).toHaveCount(0);
  const tiles = page.locator(".file-grid .file");
  await expect(tiles.first()).not.toContainText(/仅缩略图|Studio-West/);
  await tiles.first().click();
  const file = page.getByRole("dialog");
  await expect(file).toContainText("暂时无法读取原件");
  await expect(file.getByRole("link")).toHaveCount(0);
  await expect(file.getByText("新建任务", { exact: true })).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(tiles.last()).not.toContainText(/原件已缓存|Studio-West/);
  await tiles.last().click();
  await expect(file.getByRole("link")).toHaveAttribute(
    "href",
    /\/2\/download$/,
  );
  await file.getByLabel("目标打印机").selectOption("a1");
  await file.getByRole("button", { name: "新建任务" }).click();
  await expect(
    page.getByText("暂存文件或打印盘不匹配，请重新选择"),
  ).toBeVisible();
  expect(posts).toEqual([
    { limitMiB: 8 },
    { sha256: items[1].sha256, device: "a1", plate: 2, node: "" },
  ]);
  expect(requests.filter((p) => p.includes("/reprint/"))).toEqual([]);
});

test("40 studio files show 3 at root, searchable folders, multi-select and reversible organization", async ({
  page,
}) => {
  const nested = Array.from({ length: 37 }, (_, i) => ({
    sha256: (i + 1).toString(16).padStart(64, "0"),
    size: 100 + i,
    uses: [
      { ...old, filename: "转接件-" + (i + 1) + ".gcode.3mf", record: 100 + i },
    ],
    mesh: { 2: i % 2 === 0 },
  }));
  const organization: Organization = {
    revision: 7,
    folders: [{ id: 4, name: "RoboMaster 2026", parent: 0 }],
    placements: Object.fromEntries(nested.map((f) => [f.sha256, 4])),
  };
  const requests = await openFiles(page, {
    items: [...sample, ...nested],
    organization,
  });
  const dialog = page.getByRole("dialog"),
    tiles = page.locator(".file-grid .file"),
    folder = page.locator(".folder-open");
  const areas = page.getByRole("navigation", { name: "文件导航" });
  const act = page.locator(".selected-items");
  const actions: string[] = [];
  await page.route("**/manage/files/folders", (r) => {
    const d = r.request().postDataJSON();
    expect(d.revision).toBe(organization.revision++);
    actions.push(d.action);
    if (d.action === "move")
      for (const key of d.files) organization.placements[key] = d.parent;
    if (d.action === "rename") organization.names = { [d.sha]: d.name };
    if (d.action === "trash")
      organization.trash = Object.fromEntries(
        d.files.map((sha: string) => [sha, 1767000000]),
      );
    if (d.action === "restore") organization.trash = {};
    return r.fulfill({ json: organization });
  });
  await page.route("**/manage/dataset/list", (r) =>
    r.fulfill({ json: { sources: [], items: [] } }),
  );
  await expect(tiles).toHaveCount(3);
  await expect(folder).toHaveCount(1);
  await expect(folder).toContainText("37 个文件");
  await expect(page.getByText("未归类")).toHaveCount(0);
  await tiles.first().hover(); // wait for the page transition before measuring
  const before = await tiles.first().boundingBox();
  await tiles.first().click();
  await expect(dialog).toHaveCount(0);
  await expect(act).toContainText("已选 1 项");
  expect(await tiles.first().boundingBox()).toEqual(before);
  await tiles.nth(1).click({ modifiers: ["ControlOrMeta"] });
  await expect(act).toContainText("已选 2 项");
  await page.keyboard.press("Escape");
  await expect(act).toHaveCount(0);
  await folder.dblclick();
  await expect(tiles).toHaveCount(24);
  await page.getByRole("button", { name: "加载更多文件" }).click();
  await expect(tiles).toHaveCount(37);
  await page.getByLabel("列表视图").click();
  await expect(page.locator(".library")).toHaveClass(/rows/);
  await page.getByLabel("排序方式").selectOption("size");
  await expect(tiles.first()).toContainText("转接件-37");
  await page.getByRole("button", { name: "返回上一个文件夹" }).click();
  await expect(tiles).toHaveCount(3);
  await page.getByRole("button", { name: "前进" }).click();
  await expect(folder).toHaveCount(0);
  await page.getByRole("button", { name: "上一级" }).click();
  await page.getByRole("searchbox").fill("转接件-37");
  await expect(tiles).toHaveCount(1);
  await expect(tiles).toContainText("RoboMaster 2026");
  await page.getByLabel("清除文件筛选").click();
  await page.getByLabel("网格视图").click();
  await tiles.first().click({ button: "right" });
  await page.getByRole("menuitem", { name: "重命名" }).click();
  await dialog.getByLabel("文件名称").fill("底座 • 定稿.3mf");
  await dialog.getByRole("button", { name: "保存" }).click();
  await expect(tiles.first()).toContainText("底座 • 定稿");
  await tiles.first().dblclick();
  await expect(dialog).toContainText("底座 • 定稿");
  await expect(dialog).toContainText(base.filename);
  await page.keyboard.press("Escape");
  await expect(areas.getByRole("button")).toHaveText([
    "工作室文件",
    "数据集",
    "回收站",
  ]);
  await areas.getByText("工作室文件").click();
  await tiles.first().dragTo(folder);
  await expect(tiles).toHaveCount(2);
  await expect(folder).toContainText("38 个文件");
  await tiles.first().click();
  await tiles.nth(1).click({ modifiers: ["Shift"] });
  await expect(act).toContainText("已选 2 项");
  await act.getByText("移入回收站").click();
  await dialog.getByRole("button", { name: "移入回收站" }).click();
  await expect(tiles).toHaveCount(0);
  await areas.getByText("回收站").click();
  await expect(tiles).toHaveCount(2);
  await tiles.first().click();
  await act.getByText("全选").click();
  await act.getByText("恢复").click();
  await dialog.getByRole("button", { name: "恢复" }).click();
  await expect(tiles).toHaveCount(0);
  await areas.getByText("工作室文件").click();
  await expect(tiles).toHaveCount(2);
  expect(actions).toEqual(["rename", "move", "trash", "restore"]);
  expect(
    requests.filter((p) => p.startsWith("POST") && !p.includes("/dataset/")),
  ).toEqual([]);
});

test("mesh filter follows the matching plate, separates unknown and offers re-slicing only when confirmed", async ({
  page,
}) => {
  const items: PrintFile[] = [
    {
      ...sample[0],
      mesh: { 1: true, 2: false },
      slices: { 1: single, 2: dual },
    },
    { ...sample[1], mesh: { 2: false } },
    { ...sample[2], uses: [{ ...staged, downloadable: true }] },
  ];
  const requests = await openFiles(page, {
    items,
    organization: { revision: 0, folders: [], placements: {} },
  });
  const filter = page.getByLabel("筛选网格"),
    tiles = page.locator(".file-grid .file"),
    dialog = page.getByRole("dialog");
  await filter.selectOption("no");
  await expect(tiles).toHaveCount(2);
  await tiles.first().dblclick();
  await expect(dialog.getByLabel("预览打印盘")).toHaveValue("2");
  await expect(dialog).toContainText("没有完整模型网格");
  await expect(dialog.getByText("重新切片")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await filter.selectOption("yes");
  await expect(tiles).toHaveCount(1);
  await expect(tiles).toContainText("有网格");
  await tiles.dblclick();
  await expect(dialog.getByLabel("预览打印盘")).toHaveValue("1");
  await page.route("**/manage/slicing", (r) =>
    r.fulfill({
      json: [
        {
          node: "b".repeat(32),
          name: "旧版",
          presets: [{ model: "A1", diameter: "0.4" }],
        },
      ],
    }),
  );
  await dialog.getByRole("button", { name: "重新切片" }).click();
  await expect(dialog).toContainText(/暂时无法为.*切片/);
  await expect(dialog.getByRole("button", { name: "开始切片" })).toBeDisabled();
  await page.keyboard.press("Escape");
  await filter.selectOption("unknown");
  await expect(tiles).toHaveCount(1);
  await expect(tiles).toContainText("未检测");
  await tiles.dblclick();
  const checks: number[] = [];
  await page.route("**/manage/files/library/**/mesh", (r) => {
    checks.push(1);
    items[2].mesh = { 2: true, 3: false };
    return r.fulfill({ json: { hasMesh: true } });
  });
  await dialog.getByText("检测网格").click();
  await expect(dialog.getByRole("button", { name: "重新切片" })).toBeVisible();
  expect(checks).toHaveLength(1);
  expect(requests.some((q) => q.includes("/reslice/"))).toBeFalsy();
});

test("a remote reslice sends only the selected library hash, checks output, and never queues or starts", async ({
  page,
}) => {
  const { createHash } = await import("node:crypto");
  const items: PrintFile[] = [
    { ...sample[0], mesh: { 1: false, 2: true }, slices: { 2: dual } },
  ];
  const requests = await openFiles(page, {
    items,
    organization: { revision: 0, folders: [], placements: {} },
  });
  const node = "b".repeat(32);
  const presets = ["A1", "X2D"].flatMap((model) =>
    ["0.4", "0.6"].map((diameter) => ({
      model,
      diameter,
      quality: "Standard",
    })),
  );
  await page.route("**/manage/slicing", (r) =>
    r.fulfill({
      json: [
        {
          node,
          name: "切片工作站",
          engine: "Bambu Studio",
          provider: "bambu-studio",
          transport: "lan",
          busy: false,
          reslice: true,
          presets,
        },
      ],
    }),
  );
  const events: string[] = [];
  const output = Buffer.from("mock resliced bytes");
  const result = {
    sha256: createHash("sha256").update(output).digest("hex"),
    size: output.length,
    plate: 2,
    seconds: 1742,
    grams: 3.6,
    preview: true,
  };
  await page.route("**/manage/files/reslice/**", (r) => {
    const req = r.request(),
      u = new URL(req.url());
    expect(req.postDataJSON()).toEqual({ node, sha256: items[0].sha256 });
    expect(Object.fromEntries(u.searchParams)).toEqual({
      provider: "bambu-studio",
      format: "mesh",
      plate: "2",
      model: "A1",
      diameter: "0.6",
      bed: "smooth",
      material: "basic",
    });
    events.push("submit");
    return r.fulfill({
      json: {
        phase: "ready",
        id: u.pathname.split("/").pop(),
        inputSha256: items[0].sha256,
        result,
      },
    });
  });
  await page.route(
    "**/manage/mesh/peer/" + node + "/manage/slicing/jobs/**",
    (r) => {
      const path = r.request().url();
      if (path.endsWith("/cancel")) {
        events.push("release");
        return r.fulfill({ json: {} });
      }
      if (path.endsWith("/preview")) {
        events.push("info");
        return r.fulfill({
          json: {
            ...result,
            filename: "test.3mf",
            paths: true,
            top: false,
            slice: { model: "Bambu Lab A1", nozzles: [{ diameter: 0.6 }] },
            filaments: [{ id: 1, grams: 3.6, color: "#2ab567", type: "PLA" }],
          },
        });
      }
      if (path.endsWith("/preview/paths")) {
        events.push("motion");
        return r.fulfill({
          body: "M83\nF0\nL\nZ0.2\nG1 X20 Y20\nG1 X90 Y20 E1\nL\nZ0.4\nG1 X20 Y20 E1\nG1 X20 Y80 E1\nL\nZ0.6\nG1 X20 Y20 E1\n",
        });
      }
      expect(path).toMatch(/\/download$/);
      events.push("retrieve");
      return r.fulfill({ body: output });
    },
  );
  await page.route("**/manage/jobs/upload?*", (r) => {
    expect(r.request().postDataBuffer()).toEqual(output);
    events.push("stage");
    return r.fulfill({
      json: {
        sha256: result.sha256,
        model: "Bambu Lab A1",
        upload: "one",
        plates: [2],
      },
    });
  });
  await page.route("**/manage/reprint/prepare", (r) => {
    expect(r.request().postDataJSON()).toMatchObject({
      device: "a1",
      upload: "one",
      plate: 2,
    });
    events.push("check");
    return r.fulfill({
      json: {
        plate: 2,
        filename: "试件重切完成.gcode.3mf",
        model: "Bambu Lab A1",
        bed: "光面 PEI 打印板",
        nozzles: [0.6],
        filaments: [],
        canQueue: true,
        token: "token",
        reasons: [],
      },
    });
  });
  await page.locator(".file-grid .file").dblclick();
  const dialog = page.getByRole("dialog", { name: /文件详情/ });
  await dialog.getByRole("button", { name: "重新切片" }).click();
  await dialog.getByLabel("重切目标打印机").selectOption("model/X2D");
  await dialog.getByLabel("重切目标打印机").selectOption("a1");
  await dialog.getByLabel("喷嘴直径").selectOption("0.6");
  await dialog.getByLabel("打印板", { exact: true }).selectOption("smooth");
  await dialog.getByLabel("重切耗材").selectOption("basic");
  await dialog.getByText("开始切片").click();
  await expect(dialog.getByRole("link", { name: "下载切片" })).toHaveAttribute(
    "download",
    /A1-0.6mm.gcode.3mf$/,
  );
  const compare = dialog.getByRole("group", { name: "对照切片" });
  await expect(compare).toContainText("Bambu Lab A1 · 0.6 mm");
  await expect(dialog.getByRole("slider", { name: "预览层" })).toHaveValue("3");
  const read = ["submit", "retrieve", "info", "motion", "release"];
  await expect.poll(() => events.slice()).toEqual(read);
  await expect(dialog.locator(".hash code")).toHaveText(result.sha256);
  await dialog.getByRole("slider", { name: "预览层" }).press("ArrowLeft");
  await compare.getByRole("button", { name: "原切片" }).click();
  await expect(dialog.getByRole("slider", { name: "预览层" })).toHaveCount(0);
  await expect(dialog.locator(".hash code")).toHaveText(items[0].sha256);
  await compare.getByRole("button", { name: "新切片" }).click();
  await expect(dialog.getByRole("slider", { name: "预览层" })).toHaveValue("2");
  expect(events).toEqual(read);
  await dialog.getByText("查看并核对").click();
  await expect(page.getByText("试件重切完成.gcode.3mf")).toBeVisible();
  expect(events).toEqual([...read, "stage", "check"]);
  expect(requests.filter((p) => p.startsWith("POST"))).toEqual([]);
});

test("3MF 回收站显示实时引用并反馈清理跳过的任务", async ({ page }) => {
  const sha = sample[0].sha256;
  const organization: Organization = {
    revision: 1,
    folders: [],
    placements: {},
    references: { [sha]: { queue: 2 } },
  };
  await openFiles(page, {
    items: [
      { ...sample[0], uses: [...sample[0].uses, { ...queue, entry: 97 }] },
    ],
    organization,
  });
  await page.route("**/manage/dataset/list", (r) =>
    r.fulfill({ json: { sources: [] } }),
  );
  await page.route("**/manage/files/folders", (r) => {
    const body = r.request().postDataJSON();
    expect(body.revision).toBe(organization.revision);
    expect(body.files).toEqual([sha]);
    if (body.action === "trash") {
      organization.revision++;
      organization.deferred = 1;
      organization.trash = { [sha]: Math.floor(Date.now() / 1000) };
      return r.fulfill({ json: organization });
    }
    expect(body.action).toBe("purge");
    return r.fulfill({
      json: {
        ...organization,
        cleanup: { deleted: 0, skipped: 1, protected: organization.references },
      },
    });
  });
  const tile = page.locator(".file-grid .file").first();
  await tile.click();
  const actions = page.locator(".selected-items");
  await actions.getByText("移入回收站").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("2 个排队任务");
  await dialog.getByRole("button", { name: "移入回收站" }).click();
  await page
    .getByRole("navigation", { name: "文件导航" })
    .getByText("回收站")
    .click();
  await tile.click();
  await expect(page.getByText(/1 个到期的 3MF 文件/)).toBeVisible();
  await actions.getByText("永久删除").click();
  await dialog.getByRole("button", { name: "永久删除" }).click();
  await expect(page.getByText(/跳过 1 项/)).toBeVisible();
  await expect(tile).toBeVisible();
});

test("上传来源与队列、设备和目录筛选匹配同一条使用记录", async ({ page }) => {
  const org = {
    revision: 1,
    folders: [{ id: 1, parent: 0, name: "目录" }],
    placements: { [sample[2].sha256]: 1 },
  };
  await openFiles(page, {
    organization: org,
    items: [
      { ...sample[0], uses: [...sample[0].uses, staged] },
      sample[1],
      sample[2],
    ],
  });
  const tiles = page.locator(".file-grid .file");
  const source = page.getByLabel("上传来源");
  await expect(tiles).toHaveCount(2);
  await source.selectOption("web");
  await expect(tiles).toHaveCount(2);
  await expect(page.locator(".folder-grid .folder-open")).toHaveCount(0);
  await page
    .getByRole("group", { name: "筛选文件" })
    .getByText("排队中")
    .click();
  await expect(tiles).toHaveCount(0);
  await source.selectOption("mcp");
  await expect(tiles).toHaveCount(1);
  await expect(tiles.first()).toContainText("测试排队");
  await page.getByLabel("筛选设备").selectOption("x2d");
  await expect(tiles).toHaveCount(0);
  await page.getByLabel("清除文件筛选").first().click();
  await expect(source).toHaveValue("");
  await expect(tiles).toHaveCount(2);
});

test("stored project opens for slicing without staging a print", async ({
  page,
}) => {
  const sha = "d".repeat(64);
  const uploaded: PrintFile = {
    sha256: sha,
    size: 100,
    project: true,
    cachedOriginal: true,
    mesh: { 1: true },
    uses: [
      {
        kind: "cached",
        filename: "把手.3mf",
        device: "project",
        printer: "Bambu Lab A1",
        plate: 1,
        at: 1760000000,
        source: "web",
      },
    ],
  };
  const calls = await openFiles(page, { items: [uploaded] });
  await page.route("**/manage/slicing", (r) => r.fulfill({ json: [] }));
  await page.route("**/manage/files/library/*/1/download", (r) =>
    r.fulfill({ contentType: "application/octet-stream", body: "model" }),
  );
  await page.locator(".file-grid .file").dblclick();
  await expect(page.getByRole("button", { name: "新建任务" })).toHaveCount(0);
  await page.getByRole("button", { name: "工作室切片" }).click();
  await expect(page.getByText("已保存到文件库")).toBeVisible();
  await expect(page.getByText(/暂时无法为/)).toBeVisible();
  expect(calls.filter((s) => s.startsWith("POST"))).toEqual([]);
});

test("studio pins precede ordinary folders and files in both views", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 860 });
  const organization: Organization = {
    revision: 0,
    folders: [
      { id: 1, parent: 0, name: "01 归档" },
      { id: 2, parent: 0, name: "02 常用模型" },
    ],
    placements: {},
  };
  await openFiles(page, { organization });
  const shot = async (mode: string) => {
    if (process.env.PIN_SHOT)
      await page.screenshot({
        animations: "disabled",
        path: "artifacts/local-qa/pins/" + process.env.PIN_SHOT + mode + ".png",
      });
  };
  const list = page.getByLabel("列表视图");
  await expect(page.locator(".folder-open")).toHaveCount(2);
  await page.route("**/manage/files/folders", (r) => {
    const data = r.request().postDataJSON();
    expect(data.revision).toBe(organization.revision++);
    const keys = [
      ...data.files,
      ...data.folders.map((n: number) => "folder-" + n),
    ];
    const pins = new Set(organization.pins);
    for (const k of keys)
      if (data.action === "pin") pins.add(k);
      else pins.delete(k);
    organization.pins = [...pins];
    return r.fulfill({ json: organization });
  });
  await page.locator(".file-grid .file").nth(1).click({ button: "right" });
  await page.getByRole("menuitem", { name: "置顶", exact: true }).click();
  await expect(page.locator(".file-grid .pin-icon")).toHaveCount(1);
  await page.locator(".folder-open").last().click();
  await page
    .locator(".selected-items")
    .getByText("置顶", { exact: true })
    .click();
  await expect(page.locator(".pin-icon")).toHaveCount(2);
  await page.reload();
  await expect(page.locator(".pin-icon")).toHaveCount(2);
  for (const mode of ["grid", "list"]) {
    if (mode === "list") await list.click();
    await expect(page.locator(".folder-open").first()).toContainText(
      "02 常用模型",
    );
    await expect(
      page.locator(".file-grid .file").first().locator(".pin-icon"),
    ).toHaveCount(1);
    expect(
      await page
        .locator(".folder-open,.file-grid .file")
        .evaluateAll((els) => els.map((el) => !!el.querySelector(".pin-icon"))),
    ).toEqual([true, true, false, false, false]);
    await page.mouse.move(0, 0);
    await shot(mode);
  }
  await page.locator(".folder-open").first().click({ button: "right" });
  await page.getByRole("menuitem", { name: "取消置顶" }).click();
  await expect(page.locator(".pin-icon")).toHaveCount(1);
});
test("library upload imports files directly without a printer and reports each result", async ({
  page,
}) => {
  const requests = await openFiles(page, {
    items: [],
    organization: { revision: 0, folders: [], placements: {} },
  });
  const names: string[] = [];
  await page.route("**/manage/files/upload?folder=0", (r) => {
    const name = decodeURIComponent(
      r.request().headers()["x-labtender-filename"],
    );
    names.push(name);
    return r.fulfill({
      json: {
        added: true,
        attachment: name.endsWith(".txt"),
        project: name.endsWith(".stl"),
      },
    });
  });
  const chooser = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "上传文件" }).click();
  await (
    await chooser
  ).setFiles(
    ["把手.stl", "bad.txt", "工作室.3mf"].map((name) => ({
      name,
      mimeType: "application/octet-stream",
      buffer: Buffer.from("test"),
    })),
  );
  await expect(
    page.getByRole("status").filter({ hasText: "已保存切片" }),
  ).toContainText("已保存未切片模型");
  await expect(page.locator(".import-status")).toContainText("已保存文件");
  expect(names).toEqual(["把手.stl", "bad.txt", "工作室.3mf"]);
  expect(requests.filter((p) => p.startsWith("POST"))).toEqual([]);
});

test("STEP attachment preview and backup count", async ({ page }) => {
  const body = readFileSync(
    "node_modules/occt-import-js/test/testfiles/rounded-cube/rounded-cube.step",
  );
  await openFiles(page, {
    items: [
      {
        sha256: "d".repeat(64),
        size: body.length,
        attachment: true,
        cachedOriginal: true,
        backup: { hosts: ["南宁 · ThinkPad"], pending: 0 },
        uses: [
          {
            kind: "cached",
            device: "attachment",
            printer: "STEP",
            filename: "D5.step",
            at: 1760000000,
            plate: 1,
          },
        ],
      },
    ],
    organization: { revision: 0, folders: [], placements: {} },
  });
  await page.route("**/manage/files/library/**", (r) =>
    r.fulfill({ body, contentType: "application/octet-stream" }),
  );
  await expect(page.locator(".file-grid .file")).toBeVisible();
  await expect(page.locator(".file-grid .backup")).toHaveCount(0);
  await page.locator(".file-grid .file").dblclick();
  const backup = page
    .getByRole("dialog")
    .locator("details")
    .filter({ hasText: "副本详情" });
  await expect(backup.locator("p")).toBeHidden();
  await backup.locator("summary").click();
  await expect(backup.locator("p")).toContainText(
    "异地副本 1 份 · 南宁 · ThinkPad",
  );
  await expect(page.getByText(/尺寸为/)).toBeVisible({ timeout: 12000 });
  if (process.env.PHASE)
    await page.screenshot({ path: "artifacts/local-qa/step/preview.png" });
});
