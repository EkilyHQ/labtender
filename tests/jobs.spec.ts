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
  await expect(page.getByAltText("当前切片预览")).toHaveAttribute(
    "src",
    /\/top$/,
  );
  await page.getByRole("button", { name: "逐层路径" }).click();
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
  await expect(page.getByAltText("当前切片预览")).toBeVisible();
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
  await expect(page.getByAltText("当前切片预览")).toBeVisible();
  await page.getByRole("button", { name: "俯视图" }).click();
  await page.getByRole("dialog").getByLabel("关闭").click();
  await expect(page.locator(".job")).toHaveCount(0);
  await task.click();
  await expect(page.getByAltText("当前切片预览")).toBeVisible();
  await expect(page.getByAltText("当前切片预览")).toHaveAttribute(
    "src",
    /\/top$/,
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
  await expect(dialog.getByAltText("当前切片预览")).toBeVisible();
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
    await page.getByRole("button", { name: "逐层路径" }).click();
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
  const block = "G1 X10 Y10 E1\nG1 X20 Y20 E1\n".repeat(10001);
  const body = ("L\nZ0.2\n" + block).repeat(31);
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
  await page.route("**/job/sample/paths", (r) => {
    requests++;
    return r.fulfill({ body });
  });
  await page.goto("/#a1");
  for (let n = 0; n < 2; n++) {
    if (n) await page.reload();
    await page.locator("button.task-line").click();
    await page.getByRole("button", { name: "逐层路径" }).click();
    const slider = page.getByLabel("预览层");
    await expect(slider).toHaveValue("31", { timeout: 12000 });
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
  await page.getByRole("button", { name: "逐层路径" }).click();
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
