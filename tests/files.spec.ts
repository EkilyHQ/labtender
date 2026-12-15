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
  at: 1760000200,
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

test("files is a primary page; filter by source, device, hidden task name and SHA", async ({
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
  await page.getByRole("button", { name: "任务归档", exact: true }).click();
  await expect(tiles).toHaveCount(1);
  await page.getByRole("button", { name: "排队中", exact: true }).click();
  await expect(tiles).toHaveCount(2);
  await page.getByRole("button", { name: "MCP 上传" }).click();
  await expect(tiles).toHaveText([/测试排队/]);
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
  await click("全部文件");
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
  await expect(files).toHaveCount(3);
  await page.locator(".folder-open").filter({ hasText: "样件" }).click();
  await click("编辑文件夹 第一版");
  await dialog.getByLabel("文件夹名称").fill("归档");
  await dialog.getByLabel("上级文件夹").selectOption("0");
  await click("保存");
  await expect(dialog).toHaveCount(0);
  await click("全部文件");
  await page.locator(".folder-open").filter({ hasText: "归档" }).click();
  await expect(files).toHaveCount(2);
  await click("选择文件");
  await files.first().click();
  await click("移动到");
  await dialog.getByRole("radio", { name: "未归类" }).check();
  await click("移动");
  await expect(files).toHaveCount(1);
  await click("全部文件");
  await click("编辑文件夹 归档");
  await click("删除");
  await expect(dialog).toContainText("原文件和打印任务都会保留");
  await click("确认删除");
  await expect(dialog).toHaveCount(0);
  await page.locator(".folder-open").filter({ hasText: "未归类" }).click();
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
  await page.getByRole("button", { name: "本机缓存", exact: true }).click();
  const modal = page.getByRole("dialog", { name: "本机缓存" });
  await expect(modal).toContainText("12 MB / 2 GiB");
  await modal.getByRole("spinbutton").fill("8");
  await expect(modal.locator(".warn")).toBeVisible();
  await modal.getByRole("button", { name: "保存", exact: true }).click();
  await expect(modal).toHaveCount(0);
  const tiles = page.locator(".file-grid .file");
  await expect(tiles.first()).toContainText("仅缩略图");
  await tiles.first().click();
  const file = page.getByRole("dialog");
  await expect(file).toContainText("本机没有原件");
  await expect(file.getByRole("link")).toHaveCount(0);
  await expect(file.getByText("新建任务", { exact: true })).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(tiles.last()).toContainText("原件已缓存");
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
