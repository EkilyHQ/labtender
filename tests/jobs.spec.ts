import { test, expect } from "@playwright/test";
test("direct preview, top view, layers and camera", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const details: string[] = [];
  page.on("request", (r) => {
    if (/\/job\/sample$/.test(r.url())) details.push(r.url());
  });
  await page.goto("/");
  await expect(page.getByAltText("当前切片预览")).toBeVisible();
  await page.locator(".device").first().click();
  await expect(page.locator(".job")).toHaveCount(0);
  expect(details).toHaveLength(0);
  await page.locator("button.task-line").click();
  await expect(page.getByText(/42.6 g/)).toBeVisible();
  expect(details).toHaveLength(1);
  await page.getByRole("button", { name: "俯视图" }).click();
  await expect(page.locator("canvas.geometry")).toHaveAttribute(
    "data-view",
    "top",
  );
  await expect(page.getByLabel("预览层")).toHaveValue("200");
  await page.getByRole("button", { name: "当前层" }).click();
  await expect(page.getByLabel("预览层")).toHaveValue("136");
  await page.getByLabel("单层").check();
  await page.getByRole("button", { name: "全屏预览" }).click();
  await expect(page.locator(".job.large")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator(".job.large")).toHaveCount(0);
  expect(
    await page.evaluate(() => document.body.scrollWidth),
  ).toBeLessThanOrEqual(320);
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator(".job")).toHaveCount(0);
  await expect(page.getByTitle("全屏查看")).toBeVisible();
});
test("file failures leave printer art and telemetry intact", async ({
  page,
}) => {
  await page.route("**/job/**", (r) => r.fulfill({ status: 503 }));
  await page.goto("/");
  await expect(page.locator(".thumbnail svg")).toBeVisible();
  await page.locator(".device").first().click();
  await page.locator("button.task-line").click();
  await expect(page.getByRole("alert")).toContainText("当前切片暂不可用");
  await expect(page.getByRole("dialog")).toContainText("68%");
  await page.unroute("**/job/**");
  await page.getByText("重试").click();
  await expect(page.locator("canvas.geometry[data-ready=true]")).toBeVisible();
});

test("reopening the same task reuses its viewer after dismissal", async ({
  page,
}) => {
  let reads = 0;
  page.on("request", (req) => {
    if (req.url().endsWith("/job/sample")) reads++;
  });
  await page.goto("/#a1");
  const task = page.locator("button.task-line");
  await task.click();
  await expect(page.locator("canvas.geometry[data-ready=true]")).toBeVisible();
  await page.getByRole("button", { name: "俯视图" }).click();
  await page.getByRole("dialog").getByLabel("关闭").click();
  await expect(page.locator(".job")).toHaveCount(0);
  await task.click();
  await expect(page.locator("canvas.geometry[data-ready=true]")).toBeVisible();
  await expect(page.locator("canvas.geometry")).toHaveAttribute(
    "data-view",
    "top",
  );
  expect(reads).toBe(1);
});

test("live details stay current while waiting for a slice and close when a different print starts", async ({
  page,
}) => {
  await page.addInitScript(() => {
    class Events {
      constructor() {
        Object.assign(window, { testEvents: this });
      }
    }
    Object.assign(window, { EventSource: Events });
  });
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    delete data.devices[0].jobId;
    await page.evaluate((data) => {
      Object.assign(window, { testData: data });
    }, data);
    await r.fulfill({ json: data });
  });
  await page.goto("/#a1");
  const dialog = page.getByRole("dialog");
  await page.locator(".task-line").click();
  await expect(dialog).toContainText("当前任务暂无可用切片");
  const update = (jobId: string, progress: number) =>
    page.evaluate(
      ({ jobId, progress }) => {
        const { testData, testEvents } = window as any;
        Object.assign(testData.devices[0], { jobId, progress });
        testData.timestamp++;
        testEvents.onmessage({ data: JSON.stringify(testData) });
      },
      { jobId, progress },
    );
  await update("sample", 77);
  await expect(
    dialog.locator("canvas.geometry[data-ready=true]"),
  ).toBeVisible();
  await expect(dialog).toContainText("77%");
  await update("sample", 79);
  await expect(dialog).toContainText("79%");
  await update("other-run", 1);
  await expect(dialog).toHaveCount(0);
  await expect(page.locator(".task-line")).toContainText("1%");
});
test("path geometry survives reload and is scoped by plate, digest and parser", async ({
  page,
}) => {
  let paths = 0,
    workers = 0;
  const meta = { plate: 1, pathVersion: 1, sha256: "a".repeat(64) };
  await page.route("**/job/sample/timeline", async (r) => {
    const response = await r.fetch();
    const body = await response.json();
    Object.assign(body.preview, meta);
    await r.fulfill({ response, json: body });
  });
  await page.route("**/job/sample", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), ...meta },
    });
  });
  page.on("request", (r) => {
    if (r.url().endsWith("/job/sample/paths")) paths++;
  });
  page.on("worker", (w) => {
    if (w.url().includes("toolpath.worker")) workers++;
  });
  await page.goto("/#a1");
  async function view(count: number) {
    await page.locator("button.task-line").click();
    await expect(page.getByLabel("预览层")).toHaveValue("200");
    expect(paths).toBe(count);
    expect(workers).toBe(count);
    await page.keyboard.press("Escape");
    await expect(page.locator(".job")).toHaveCount(0);
  }
  await view(1);
  await view(1);
  await expect
    .poll(() =>
      page.evaluate(async () => {
        if (
          !(await indexedDB.databases()).some(
            (d) => d.name === "labtender-toolpaths",
          )
        )
          return 0;
        return new Promise<number>((resolve) => {
          const req = indexedDB.open("labtender-toolpaths");
          req.onsuccess = () => {
            const db = req.result;
            const read = db.transaction("plots").objectStore("plots").count();
            read.onsuccess = () => resolve(read.result);
            db.close();
          };
        });
      }),
    )
    .toBe(1);
  await page.reload();
  await view(1);
  meta.plate++;
  await page.reload();
  await view(2);
  meta.pathVersion++;
  await page.reload();
  await view(3);
  meta.sha256 = "b".repeat(64);
  await page.reload();
  await view(4);
});
test("dense plate survives the old 600k segment ceiling and reload", async ({
  page,
}) => {
  await page.addInitScript(() => {
    new MutationObserver(() => {
      const bar = document.querySelector<HTMLProgressElement>(".job progress");
      if (bar && bar.position > 0 && bar.position < 1)
        document.body.dataset.parsed = "yes";
    }).observe(document, {
      subtree: true,
      attributes: true,
      attributeFilter: ["value"],
    });
  });
  const block = "G1 X10 Y10 E1\nG1 X20 Y20 E1\n".repeat(10001);
  const body = ("L\nZ0.2\n" + block).repeat(31);
  await page.route("**/job/sample/timeline", async (r) => {
    const response = await r.fetch();
    const body = await response.json();
    Object.assign(body.preview, {
      plate: 1,
      pathVersion: 1,
      sha256: "d".repeat(64),
    });
    await r.fulfill({ response, json: body });
  });
  // The card can start parsing before the viewer mounts. Hold the cold
  // response until its progress UI is visible.
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let requests = 0;
  await page.route("**/job/sample", async (r) => {
    const resp = await r.fetch();
    await r.fulfill({
      response: resp,
      json: {
        ...(await resp.json()),
        plate: 1,
        pathVersion: 1,
        sha256: "d".repeat(64),
      },
    });
  });
  await page.route("**/job/sample/paths", async (r) => {
    await gate;
    requests++;
    return r.fulfill({ body });
  });
  await page.goto("/#a1");
  for (let n = 0; n < 2; n++) {
    if (n) await page.reload();
    await page.locator("button.task-line").click();
    if (!n) {
      try {
        await expect(page.locator(".job progress")).toBeVisible();
      } finally {
        release();
      }
    }
    const slider = page.getByLabel("预览层");
    await expect(slider).toHaveValue("31", { timeout: 12000 });
    await expect(page.locator(".job progress")).toHaveCount(0);
    if (!n)
      await expect(page.locator("body")).toHaveAttribute("data-parsed", "yes");
    await page.getByLabel("单层").check();
    await slider.press("Home");
    await expect(slider).toHaveValue("1");
    expect(requests).toBe(1);
  }
});
test("planned pause markers navigate only the preview and leave dragging available", async ({
  page,
}) => {
  await page.route("**/job/sample", async (r) => {
    const resp = await r.fetch();
    await r.fulfill({
      response: resp,
      json: { ...(await resp.json()), pauseLayers: [1, 60, 180, 200, 201] },
    });
  });
  await page.goto("/#a1");
  await page.locator("button.task-line").click();
  const slider = page.getByLabel("预览层");
  await expect(slider).toHaveValue("200");
  await expect(page.locator(".pause-mark")).toHaveCount(4);
  const center = () =>
    page
      .locator(".pause-mark")
      .nth(1)
      .evaluate((el) => {
        const rect = el.getBoundingClientRect();
        return rect.x + rect.width / 2;
      });
  const anchor = await center();
  await page.locator(".pause-mark").nth(1).hover();
  await page.mouse.down();
  await page
    .locator(".pause-mark")
    .nth(1)
    .evaluate(async (el) => {
      await Promise.all(el.getAnimations().map((a) => a.finished));
    });
  expect(await center()).toBeCloseTo(anchor, 1);
  await page.mouse.up();
  for (const n of [60, 180, 1, 200]) {
    const mark = page.getByRole("button", {
      name: "预览第 " + n + " 层暂停点",
      exact: true,
    });
    await mark.click();
    await expect(slider).toHaveValue(String(n));
    await expect(mark).toHaveAttribute("aria-pressed", "true");
    expect(await center()).toBeCloseTo(anchor, 1);
    expect(
      await mark
        .locator("span")
        .evaluate((el) => el.offsetHeight <= el.parentElement!.offsetHeight),
    ).toBe(true);
  }
  await slider.press("ArrowLeft");
  await expect(slider).toHaveValue("199");
});

test("printed coordinates, orbit and multi-color layers share one plate", async ({
  page,
}) => {
  await page.route("**/job/sample", async (r) => {
    const response = await r.fetch();
    await r.fulfill({
      response,
      json: {
        ...(await response.json()),
        bedType: "Smooth PEI Plate",
        slice: {
          filaments: [
            { id: 2, materialName: "PLA Translucent", color: "204DE8" },
            {
              id: 1,
              materialName: "PLA Basic",
              color: "EF1522",
              colorName: "红色",
            },
          ],
        },
        filaments: [
          { id: 1, grams: 1, color: "#ef1522" },
          { id: 2, grams: 1, color: "#204de8" },
        ],
      },
    });
  });
  await page.route("**/job/sample/paths", (r) =>
    r.fulfill({
      body: "M83\nF0\nL\nZ0.2\nG1 X20 Y20\nG1 X90 Y20 E1\nL\nZ0.4\nG1 X20 Y20 E1\nF1\nG1 X20 Y80 E1\nL\nZ0.6\nG1 X20 Y20 E1\n",
    }),
  );
  await page.goto("/#a1");
  await page.locator("button.task-line").click();
  const model = page.locator("canvas.geometry[data-ready=true]");
  await expect(model).toBeVisible();
  await expect(page.locator(".plate-name")).toHaveText("光面 PEI 打印板");
  await page.getByRole("button", { name: "俯视图" }).click();
  await expect(model).toHaveAttribute("data-view", "top");
  await expect
    .poll(() =>
      model.evaluate((el: HTMLCanvasElement) => {
        const ctx = el.getContext("2d")!;
        const data = ctx.getImageData(0, 0, el.width, el.height).data;
        const colors = new Set<string>();
        for (let i = 0; i < data.length; i += 4)
          if (data[i + 3] > 50) {
            const index = i / 4;
            if (
              index % el.width > el.width / 2 ||
              index / el.width < el.height / 2
            )
              return "wrong quadrant";
            colors.add(data[i] > data[i + 2] ? "red" : "blue");
          }
        return [...colors].sort().join();
      }),
    )
    .toBe("blue,red");
  const box = (await model.boundingBox())!;
  await page.mouse.move(box.x + 80, box.y + 80);
  await page.mouse.down();
  await page.mouse.move(box.x + 120, box.y + 40);
  await page.mouse.up();
  await expect(model).toHaveAttribute("data-view", "orbit");
  const rail = page.locator(".layers .color-track");
  expect(
    await rail.evaluate(async (el) => {
      const img = new Image();
      img.src = getComputedStyle(el).backgroundImage.slice(5, -2);
      await img.decode();
      const c = document.createElement("canvas");
      const ctx = c.getContext("2d")!;
      ctx.drawImage(img, 0, 0);
      return [
        [0, 5],
        [2, 5],
        [2, 25],
        [3, 5],
      ].map(([x, y]) => ctx.getImageData(x, y, 1, 1).data[0]);
    }),
  ).toEqual([239, 239, 32, 32]);
  await page.getByLabel("单层").check();
  await page.getByLabel("预览层").press("Home");
  await expect(page.getByLabel("预览层")).toHaveValue("1");
  await expect(page.getByRole("group", { name: "预览视图" })).toHaveCount(0);
  const tip = page.locator(".layer-tip");
  const slider = (await page.getByLabel("预览层").boundingBox())!;
  const y = slider.y + slider.height / 2;
  await page.mouse.move(slider.x + 8, y);
  await page.mouse.down();
  await expect(tip).toHaveText("红色 · PLA Basic");
  await page.mouse.move(slider.x + slider.width / 2, y);
  await expect(tip).toHaveText("红色 · PLA Basic#204DE8 · PLA Translucent");
  await page.mouse.move(slider.x + slider.width - 8, y);
  await expect(tip).toHaveText("#204DE8 · PLA Translucent");
  await page.mouse.move(0, 0);
  await page.mouse.up();
  await expect(tip).toHaveCount(0);
});

test("unavailable geometry leaves the sliced preview usable", async ({
  page,
}) => {
  await page.route("**/job/sample/paths", (r) => r.fulfill({ status: 503 }));
  await page.goto("/#a1");
  await page.locator("button.task-line").click();
  await expect(page.locator(".job .loading")).toContainText("无法生成三维预览");
  await expect(page.locator(".job .picture img")).toBeVisible();
  await page.unroute("**/job/sample/paths");
  await page.locator(".job").getByText("重试").click();
  await expect(page.locator("canvas.geometry[data-ready=true]")).toBeVisible();
});

test("loading a path has no guessed percentage and failure clears progress", async ({
  page,
}) => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/job/sample/paths", async (r) => {
    await gate;
    await r.fulfill({ status: 503 });
  });
  await page.goto("/#a1");
  await page.locator("button.task-line").click();
  const bar = page.locator(".job progress");
  try {
    await expect(bar).toHaveAccessibleName(/从看板读取打印路径/);
    expect(await bar.evaluate((el: HTMLProgressElement) => el.position)).toBe(
      -1,
    );
  } finally {
    release();
  }
  await expect(page.locator(".job .loading")).toContainText("无法生成三维预览");
  await expect(bar).toHaveCount(0);
});

test("live rail matches preview colors and retains a past pause at layer 5 of 13", async ({
  page,
}) => {
  const data = await (await page.request.get("/api/v1/overview")).json();
  Object.assign(
    data.devices.find((x: any) => x.id === "a1"),
    { minutes: 81, layer: 5, layers: 13, progress: 41, nextPause: null },
  );
  await page.addInitScript(() => {
    Object.defineProperty(window, "EventSource", { value: class {} });
  });
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  const filaments = ["000000", "FFFFFF", "91928E", "9B452C"].map(
    (color, i) => ({
      id: i + 1,
      color,
      type: "PLA Basic",
      slot: i,
      colorName: ["黑色", "白色", "灰色", "棕色"][i],
    }),
  );
  const preview = {
    paths: true,
    plate: 1,
    pathVersion: 1,
    sha256: "f".repeat(64),
    pauseLayers: [5],
    filaments: filaments.map((f) => ({ ...f, grams: 1, color: "#" + f.color })),
  };
  await page.route("**/job/sample/timeline", (r) =>
    r.fulfill({
      json: {
        start: data.timestamp - 3000,
        filaments,
        preview,
        bands: [
          [0, 1],
          [0.76, 3],
          [0.8, 2],
          [0.84, 3],
        ],
      },
    }),
  );
  await page.route("**/job/sample", (r) =>
    r.fulfill({ json: { ...preview, filename: "test.3mf" } }),
  );
  let reads = 0;
  await page.route("**/job/sample/paths", (r) => {
    reads++;
    return r.fulfill({
      body:
        "M83\n" +
        Array.from(
          { length: 13 },
          (_, i) =>
            "L\nZ" +
            (i + 1) * 0.2 +
            "\n" +
            (i < 7 ? [3] : i < 9 ? [0, 3] : i < 11 ? [0] : [1, 2])
              .map((n) => "F" + n + "\nG1 X20 Y20\nG1 X90 Y20 E1\n")
              .join(""),
        ).join(""),
    });
  });
  await page.goto("/#a1");
  const area = page.locator(".task-line");
  const rail = area.locator(".color-track");
  await expect(rail).toHaveCSS("background-image", /data:image/);
  await expect(area.locator(".pause-mark")).toHaveText("5");
  await page.locator("button.task-line").click();
  await expect(page.getByLabel("预览层")).toHaveValue("13");
  expect(
    await rail.evaluate((e) => getComputedStyle(e).backgroundImage),
  ).toEqual(
    await page
      .locator(".job .color-track")
      .evaluate((e) => getComputedStyle(e).backgroundImage),
  );
  expect(reads).toBe(1);
  const thumb = await area.locator(".live-thumb").boundingBox();
  const mark = await area.locator(".pause-mark").boundingBox();
  expect(
    Math.abs(thumb!.x + thumb!.width / 2 - mark!.x - mark!.width / 2),
  ).toBeLessThan(1);
});
