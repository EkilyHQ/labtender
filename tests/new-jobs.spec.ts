import { expect, test, type Page } from "@playwright/test";

async function fixture(
  page: Page,
  device: string,
  manage = true,
  demo = false,
) {
  await page.addInitScript(() => {
    Object.assign(window, { EventSource: class {} });
  });
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    data.demo = demo;
    for (const d of data.devices) {
      if (d.kind === "3d")
        Object.assign(d, {
          canReprint: true,
          printQueue: { revision: 0, items: [] },
          state: "FINISH",
          online: true,
        });
      if (d.kind === "photo")
        Object.assign(d, {
          accepting: true,
          online: true,
          ribbon: 78,
          media: "na_index-4x6_4x6in",
          state: "IDLE",
          errors: [],
        });
    }
    await r.fulfill({ json: data });
  });
  await page.route("**/api/v1/access", (r) => r.fulfill({ json: { manage } }));
  await page.route("**/api/v1/devices/*/live", (r) => r.abort());
  await page.goto("/#" + device);
  await expect(page.locator("main h1")).toBeVisible();
  return page.getByRole("button", { name: "新建任务" });
}

const sample = {
  name: "底座.gcode.3mf",
  mimeType: "application/octet-stream",
  buffer: Buffer.from("test-binary"),
};
const plan = {
  filename: "底座-abcdef01.gcode.3mf",
  storage: "ftps",
  model: "Bambu Lab A1",
  printer: "A1",
  plate: 2,
  bed: "纹理 PEI 打印板",
  nozzles: [0.4],
  token: "checked",
  canQueue: true,
  reasons: [],
  filaments: [
    {
      index: 0,
      type: "PLA",
      materialName: "PLA Basic",
      profile: "GFA00",
      grams: 4,
      tool: 0,
      color: "FFFFFF",
      colorName: "玉石白",
      suggested: null,
      choices: [
        {
          id: 1,
          label: "AMS Lite 1 · 2",
          profile: "GFA00",
          color: "000000",
          colorName: "黑色",
        },
      ],
    },
  ],
};

test("3MF requires a plate, a deliberate remap and explicit confirmation", async ({
  page,
}) => {
  const calls: unknown[] = [];
  await page.route("**/manage/jobs/upload?*", (r) => {
    expect(r.request().postDataBuffer()).toEqual(sample.buffer);
    expect(r.request().headers()["x-labtender-filename"]).toBe(
      encodeURIComponent(sample.name),
    );
    expect(r.request().headers()["content-type"]).toBe(
      "application/octet-stream",
    );
    return r.fulfill({
      json: { upload: "one", plates: [1, 2], model: plan.model },
    });
  });
  await page.route("**/manage/reprint/*", (r) => {
    calls.push(r.request().postDataJSON());
    return r.fulfill({
      json: r.request().url().endsWith("prepare")
        ? plan
        : { status: "accepted" },
    });
  });
  const button = await fixture(page, "a1");
  await button.click();
  const modal = page.getByRole("dialog");
  await modal.getByLabel("选择 3MF 文件").setInputFiles(sample);
  await expect(
    modal.getByRole("combobox", { name: "选择打印盘" }),
  ).toBeVisible();
  expect(calls).toEqual([]);
  await modal.locator(".plates select").selectOption("2");
  await expect(modal).toContainText("PLA Basic · 玉石白");
  await expect(
    modal.getByRole("button", { name: "核对打印板" }),
  ).toBeDisabled();
  const start = modal.getByRole("button", { name: "开始打印" });
  await modal.locator(".mapping select").selectOption("1");
  await page.route("**/manage/reprint/bed", (r) => {
    calls.push(r.request().postDataJSON());
    return r.fulfill({
      json: { check: "new-bed", expiresIn: 89, saving: false },
    });
  });
  await modal.getByRole("button", { name: "核对打印板" }).click();
  await expect(start).toBeDisabled();
  await modal.getByRole("checkbox").check();
  await start.click();
  await expect(modal).toContainText("打印机已接收");
  expect(calls).toEqual([
    { device: "a1", upload: "one", plate: 2 },
    { token: "checked" },
    {
      token: "checked",
      check: "new-bed",
      cleared: true,
      confirmed: true,
      slots: [1],
    },
  ]);
});

test("busy uploaded plate can queue and be reviewed from the head without an archive", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 600 });
  await page.emulateMedia({ colorScheme: "dark" });
  const calls: unknown[] = [];
  await page.route("**/manage/jobs/upload?*", (r) =>
    r.fulfill({ json: { upload: "two", plates: [2], model: plan.model } }),
  );
  await page.route("**/manage/reprint/*", (r) => {
    const body = r.request().postDataJSON();
    calls.push(body);
    return r.fulfill({
      json: r.request().url().endsWith("queue")
        ? {
            revision: 1,
            items: [
              { id: 1, record: null, task: "底座", plate: 2, seconds: 1800 },
            ],
          }
        : body.entry
          ? plan
          : { ...plan, token: null, reasons: ["打印机正在执行任务"] },
    });
  });
  await (await fixture(page, "a1")).click();
  const modal = page.getByRole("dialog");
  await modal.getByLabel("选择 3MF 文件").setInputFiles(sample);
  await expect(modal).toContainText("打印机正在执行任务");
  await expect(modal).toContainText("未匹配原色");
  await expect(modal.getByRole("combobox")).toHaveCount(0);
  await expect(modal.getByText("开始打印")).toHaveCount(0);
  await expect(modal).toContainText("玉石白");
  expect(
    await modal.evaluate((e) => e.scrollWidth <= e.clientWidth),
  ).toBeTruthy();
  await modal.getByRole("button", { name: "加入队列" }).click();
  await expect(page.locator(".queue-list")).toContainText("底座");
  await page.getByText("核对首项", { exact: true }).click();
  await expect(modal).toContainText("核对队首任务");
  await expect(modal.getByRole("button", { name: "核对打印板" })).toBeVisible();
  expect(calls).toEqual([
    { device: "a1", upload: "two", plate: 2 },
    { device: "a1", revision: 0, upload: "two", plate: 2 },
    { device: "a1", entry: 1, record: null },
  ]);
});

test("wrong model can be replaced, cancellation clears the staged document", async ({
  page,
}) => {
  let uploads = 0,
    discarded = "";
  await page.route("**/manage/jobs/upload?*", (r) =>
    ++uploads === 1
      ? r.fulfill({
          status: 409,
          json: { detail: "此文件为 Bambu Lab X2D 切片" },
        })
      : r.fulfill({ json: { upload: "drop", plates: [2], model: plan.model } }),
  );
  await page.route("**/manage/reprint/prepare", (r) =>
    r.fulfill({ json: plan }),
  );
  await page.route("**/manage/jobs/discard", (r) => {
    discarded = r.request().postDataJSON().upload;
    return r.fulfill({ json: { ok: true } });
  });
  await (await fixture(page, "a1")).click();
  const modal = page.getByRole("dialog");
  await modal.getByLabel("选择 3MF 文件").setInputFiles(sample);
  await expect(modal.getByRole("alert")).toContainText("X2D");
  await modal.getByLabel("选择 3MF 文件").setInputFiles(sample);
  await expect(modal).toContainText("玉石白");
  await page.keyboard.press("Escape");
  await expect.poll(() => discarded).toBe("drop");
});

test("photo preview is local and printable only once, using the rendered JPEG", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const calls: string[] = [];
  await page.route("**/manage/jobs/**", async (r) => {
    const u = new URL(r.request().url());
    calls.push(u.pathname);
    if (u.pathname === "/manage/jobs/upload") {
      expect(u.searchParams.get("media")).toBe("na_index-4x6_4x6in");
      expect(u.searchParams.get("device")).toBe("photo");
      const file = r.request().postDataBuffer()!;
      expect([...file.subarray(0, 2)]).toEqual([255, 216]);
      const sof = file.indexOf(Buffer.from([255, 192]));
      expect([file.readUInt16BE(sof + 7), file.readUInt16BE(sof + 5)]).toEqual([
        1200, 1800,
      ]);
      return r.fulfill({
        json: { upload: "jpeg", media: "na_index-4x6_4x6in" },
      });
    }
    expect(r.request().postDataJSON()).toEqual({
      device: "photo",
      upload: "jpeg",
      confirmed: true,
    });
    await r.abort();
  });
  const button = await fixture(page, "photo");
  await expect(page.locator("main .title")).not.toContainText("上次上报");
  await button.click();
  const modal = page.getByRole("dialog");
  const input = modal.getByLabel("选择照片");
  await input.setInputFiles({
    name: "oops.png",
    mimeType: "image/png",
    buffer: Buffer.from("bad"),
  });
  await expect(modal.getByRole("alert")).toContainText("无法读取");
  const pixels = await page.evaluate(() => {
    const c = document.createElement("canvas");
    c.width = 640;
    c.height = 240;
    c.getContext("2d")!.fillRect(0, 0, 640, 240);
    return c.toDataURL().split(",")[1];
  });
  await input.setInputFiles({
    name: "sample.png",
    mimeType: "image/png",
    buffer: Buffer.from(pixels, "base64"),
  });
  await expect(modal.getByAltText("打印范围预览")).toBeVisible();
  const source = await modal.getByAltText("打印范围预览").getAttribute("src");
  await modal.getByText("居中铺满").click();
  await expect(modal.getByAltText("打印范围预览")).not.toHaveAttribute(
    "src",
    source!,
  );
  expect(calls).toEqual([]);
  await modal.getByText("确认打印").click();
  await expect(modal).toContainText("尚未确认是否接收");
  await expect(modal.getByText("确认打印")).toHaveCount(0);
  expect(calls).toEqual(["/manage/jobs/upload", "/manage/jobs/photo/start"]);
});

test("read-only and demo clients cannot create jobs", async ({ page }) => {
  await expect(await fixture(page, "photo", false)).toHaveCount(0);
  await page.unrouteAll();
  await page.goto("about:blank");
  await expect(await fixture(page, "a1", true, true)).toHaveCount(0);
});
