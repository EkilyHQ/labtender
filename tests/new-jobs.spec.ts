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
  const left = await modal.locator(".model-pane").boundingBox();
  const right = await modal.locator(".config-pane").boundingBox();
  expect(right!.x).toBeGreaterThanOrEqual(left!.x + left!.width - 1);
  const pending = page.waitForEvent("download");
  await modal.getByRole("link", { name: "下载模型" }).click();
  const download = await pending;
  expect(download.suggestedFilename()).toBe(sample.name);
  expect(
    await (await import("node:fs/promises")).readFile(await download.path()),
  ).toEqual(sample.buffer);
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

for (const ambiguous of [false, true]) {
  test(
    "cross-nozzle swap guidance, ambiguous = " + ambiguous,
    async ({ page }) => {
      const yellow = {
        ...plan.filaments[0],
        color: "F4EE2A",
        colorName: "黄色",
        tool: 1,
        otherNozzle: { number: 1, label: "外置 2" },
      };
      const pink = {
        ...plan.filaments[0],
        index: 1,
        color: "F55A74",
        colorName: "粉色",
        tool: 0,
        otherNozzle: { number: 2, label: "AMS 1 · 1" },
      };
      const slot = {
        id: 0,
        label: "AMS 1 · 1",
        profile: "GFA00",
        color: pink.color,
        colorName: "粉色",
      };
      Object.assign(slot, { remaining: 26 });
      yellow.choices = [slot];
      if (ambiguous)
        yellow.choices.push({ ...slot, id: 1, label: "AMS 1 · 2" });
      pink.choices = [
        {
          id: 255,
          label: "外置 2",
          profile: "GFA00",
          color: yellow.color,
          colorName: "黄色",
        },
      ];
      await page.route("**/manage/jobs/upload?*", (r) =>
        r.fulfill({
          json: { upload: "one", plates: [1], model: "Bambu Lab X2D" },
        }),
      );
      await page.route("**/manage/reprint/prepare", (r) =>
        r.fulfill({
          json: {
            ...plan,
            plate: 1,
            model: "Bambu Lab X2D",
            printer: "X2D",
            nozzles: [0.4, 0.4],
            filaments: [yellow, pink],
          },
        }),
      );
      await (await fixture(page, "x2d")).click();
      const modal = page.getByRole("dialog");
      await modal.getByLabel("选择 3MF 文件").setInputFiles(sample);
      await expect(modal.locator(".feed-notice")).toContainText(
        ambiguous ? "原色在另一支喷嘴上" : "请对调这两卷耗材",
      );
      if (!ambiguous) {
        await expect(modal).toContainText("将黄色装入 AMS 1 · 1");
        await expect(modal).toContainText("将粉色装入 外置 2");
        const diagram = modal.getByRole("region", { name: "换料示意" });
        const route = diagram.locator(".routes");
        const end = await route.evaluate((el) => {
          const tip = el.querySelector("path")!.getBoundingClientRect();
          const slot = el
            .parentElement!.querySelector(".bay.chosen")!
            .getBoundingClientRect();
          return (
            tip.left >= slot.left &&
            tip.left <= slot.right &&
            Math.abs(tip.bottom - slot.top) < 20
          );
        });
        expect(end).toBeTruthy();
        const bay = diagram.locator(".bay.chosen");
        await expect(bay).toHaveAttribute("title", "粉色");
        await expect(diagram.locator(".bay.chosen")).toHaveAttribute(
          "data-level",
          "26",
        );
        await expect(diagram.locator(".bay")).toHaveCount(4);
        await expect(diagram.locator(".bay").last()).toHaveAttribute(
          "title",
          "颜色未知",
        );
        await expect(diagram.getByRole("button")).toHaveCount(0);
        await expect(diagram.locator(".stand")).toHaveAttribute(
          "data-level",
          "unknown",
        );
        await expect(modal.locator(".mapping select").first()).toHaveJSProperty(
          "selectedIndex",
          0,
        );
      } else {
        await expect(
          modal.getByRole("region", { name: "换料示意" }),
        ).toHaveCount(0);
      }
      await expect(
        modal.getByRole("button", { name: "核对打印板" }),
      ).toBeDisabled();
    },
  );
}

test("new jobs use the shared interactive layer viewer without dispatching or leaking upload handles", async ({
  page,
}) => {
  const requests: number[] = [];
  const mutations: string[] = [];
  let release!: () => void;
  const waiting = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/manage/**", async (r) => {
    if (new URL(r.request().url()).pathname === "/manage/chat") {
      expect(r.request().method()).toBe("GET");
      return r.fulfill({ json: { enabled: false } });
    }
    if (new URL(r.request().url()).pathname === "/manage/history-links/costs") {
      expect(r.request().method()).toBe("GET");
      return r.fulfill({ json: {} });
    }
    const url = new URL(r.request().url());
    expect(url.href).not.toContain("private-handle");
    if (url.pathname.endsWith("/upload"))
      return r.fulfill({
        json: { upload: "private-handle", plates: [1, 2], model: plan.model },
      });
    const data = r.request().postDataJSON();
    if (url.pathname.endsWith("/prepare"))
      return r.fulfill({
        json: {
          ...plan,
          plate: data.plate,
          preview: {
            filename: plan.filename,
            plate: data.plate,
            size: sample.buffer.length,
            paths: true,
            cover: false,
            top: false,
            pauseLayers: [2],
            filaments: [
              { id: 1, type: "PLA", color: "#AA0000", grams: 2 },
              { id: 2, type: "PLA", color: "#00BB00", grams: 2 },
            ],
          },
        },
      });
    if (url.pathname.endsWith("/paths")) {
      expect(r.request().method()).toBe("POST");
      expect(r.request().headers()["x-labtender"]).toBe("manage");
      expect(data).toEqual({
        device: "a1",
        upload: "private-handle",
        plate: data.plate,
      });
      requests.push(data.plate);
      if (data.plate === 2) return r.fulfill({ status: 409 });
      await waiting;
      return r.fulfill({
        body: "M83\nL\nZ0.2\nF0\nG1 X1 Y1\nG1 X20 Y2 E1\nL\nZ0.4\nF1\nG1 X20 Y20 E1\nL\nZ0.6\nG1 X2 Y20 E1\n",
      });
    }
    if (!url.pathname.endsWith("/discard")) mutations.push(url.pathname);
    return r.fulfill({ json: {} });
  });
  await (await fixture(page, "a1")).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("选择 3MF 文件").setInputFiles(sample);
  const plates = dialog.getByLabel("选择打印盘");
  await plates.selectOption("1");
  await expect(
    dialog.getByRole("progressbar", { name: /正在从看板/ }),
  ).toBeVisible();
  release();
  const slider = dialog.getByLabel("预览层");
  await expect(slider).toHaveValue("3");
  const colors = await dialog.locator(".color-track").evaluate(async (el) => {
    const image = new Image();
    image.src = getComputedStyle(el).backgroundImage.slice(5, -2);
    await image.decode();
    const ctx = document.createElement("canvas").getContext("2d")!;
    ctx.drawImage(image, 0, 0);
    return [0, image.width - 1].map((x) =>
      Array.from(ctx.getImageData(x, 0, 1, 1).data),
    );
  });
  expect(colors).toEqual([
    [170, 0, 0, 255],
    [0, 187, 0, 255],
  ]);
  await dialog.getByRole("button", { name: "预览第 2 层暂停点" }).click();
  await expect(slider).toHaveValue("2");
  await dialog.getByLabel("单层").check();
  await dialog.getByRole("button", { name: "俯视图" }).click();
  await expect(dialog.locator("canvas.geometry")).toHaveAttribute(
    "data-view",
    "top",
  );
  await dialog.getByLabel("全屏预览").click();
  await expect(dialog.getByLabel("退出模型全屏")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel("单层")).toBeChecked();
  await plates.selectOption("2");
  await expect(dialog.getByText(/暂存切片不可用/)).toBeVisible();
  await expect(slider).toHaveCount(0);
  await expect(dialog.getByRole("link", { name: "下载模型" })).toHaveAttribute(
    "download",
    sample.name,
  );
  await dialog.getByRole("button", { name: "重试" }).click();
  await expect.poll(() => requests).toEqual([1, 2, 2]);
  expect(mutations).toEqual([]);
});

test("the current job and a queued job offer separate, exact original files", async ({
  page,
}) => {
  const key = "a".repeat(24);
  await fixture(page, "a1");
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    data.demo = false;
    Object.assign(
      data.devices.find((d: { id: string }) => d.id === "a1"),
      {
        state: "RUNNING",
        online: true,
        canReprint: true,
        jobId: key,
        task: "当前底座",
        printQueue: {
          revision: 2,
          items: [{ id: 2, record: null, plate: 2, task: "下一个底座" }],
        },
      },
    );
    await r.fulfill({ json: data });
  });
  for (const path of ["job/" + key, "queue/2"])
    await page.route("**/api/v1/devices/a1/" + path, (r) =>
      r.fulfill({
        json: {
          filename: "切片.3mf",
          plate: 2,
          cover: false,
          top: false,
          paths: false,
        },
      }),
    );
  await page.reload();
  const link = page.getByRole("link", { name: "下载原文件" });
  await page.locator("button.task-line").click();
  await expect(link).toHaveAttribute(
    "href",
    "/manage/files/job/a1/" + key + "/download",
  );
  await page.keyboard.press("Escape");
  await page.locator("button.queue-item").click();
  await expect(link).toHaveAttribute(
    "href",
    "/manage/files/queue/a1/2/download",
  );
});
