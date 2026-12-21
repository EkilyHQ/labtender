import { expect, test, type Page } from "@playwright/test";

test.use({ timezoneId: "Asia/Taipei" });
const now = Date.parse("2026-12-13T00:30:00+08:00") / 1000;
async function scenario(page: Page) {
  const overview = await (await page.request.get("/api/v1/overview")).json();
  const a = overview.devices[0];
  overview.timestamp = now;
  Object.assign(a, { state: "RUNNING", task: "长任务", minutes: 60 });
  await page.addInitScript(() => {
    Object.defineProperty(window, "EventSource", {
      value: class {
        constructor() {
          (window as any).timelineStream = this;
        }
      },
    });
  });
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: overview }));
  const tasks = [
    {
      id: 10,
      device: "a1",
      first: now - 11 * 3600,
      seen: now - 60,
      open: true,
      state: "RUNNING",
      task: a.task,
    },
    {
      id: 8,
      device: "x2d",
      first: now - 4800,
      ended: now - 600,
      open: false,
      state: "FINISH",
      task: "校准文件",
      calibration: true,
    },
    {
      id: 7,
      device: "x2d",
      first: now - 16 * 3600,
      ended: now - 14 * 3600,
      open: false,
      state: "CANCELLED",
      task: "取消任务",
    },
    {
      id: 5,
      device: "photo",
      first: now - 1800,
      ended: now - 1720,
      open: false,
      state: "FINISH",
      task: "相片一",
    },
    {
      id: 4,
      device: "photo",
      first: now - 1910,
      ended: now - 1820,
      open: false,
      state: "FINISH",
      task: "相片二",
    },
  ];
  await page.route(/\/api\/v1\/print-history\/\d+$/, (r) => {
    const id = Number(r.request().url().split("/").pop());
    const item = tasks.find((t) => t.id === id);
    if (!item) return r.fulfill({ status: 404 });
    return r.fulfill({
      json: {
        ...item,
        open: false,
        state: item.open ? "FINISH" : item.state,
        printer: item.device,
        format: item.device === "photo" ? "image/jpeg" : undefined,
        errors: [],
      },
    });
  });
  let reads = 0;
  await page.route("**/api/v1/print-timeline?days=7", (r) => {
    reads++;
    return r.fulfill({ json: { items: tasks } });
  });
  async function update(change: object) {
    Object.assign(a, change);
    overview.timestamp += 2;
    await page.evaluate(
      (d) =>
        (window as any).timelineStream.onmessage({ data: JSON.stringify(d) }),
      overview,
    );
  }
  return { update, reads: () => reads };
}

test("overview plots the real history endpoint and opens a device", async ({
  page,
}) => {
  await page.goto("/");
  const chart = page.getByRole("region", { name: "任务甘特图" });
  await expect(chart.locator(".lane")).toHaveCount(3);
  await expect(chart.locator(".bar.running")).toContainText("Gridfinity");
  await expect(chart.locator(".bar.running .estimate")).toBeVisible();
  expect(
    await chart.evaluate((el) =>
      el.nextElementSibling?.classList.contains("studio-report") &&
      el.nextElementSibling.nextElementSibling?.classList.contains("device-group"),
    ),
  ).toBe(true);
  await chart.locator(".who").first().click();
  await expect(page).toHaveURL(/#a1$/);
  await expect(chart).toHaveCount(0);
  await page.goto("/#type/3d");
  await expect(page.locator(".device")).toHaveCount(2);
  await expect(page.locator(".studio-report")).toHaveCount(0);
  await expect(chart).toHaveCount(0);
});

test("cross-midnight clipping and ETA use the same clock as the overview", async ({
  page,
}) => {
  const data = await scenario(page);
  await page.goto("/");
  const chart = page.locator(".gantt");
  const running = chart.locator(".bar.running");
  await expect(chart.locator(".dates")).toHaveText("12/12 – 12/13");
  await expect(chart.locator(".axis b")).toHaveText("00:30");
  await expect(running).toHaveClass(/cut/);
  const row = chart.locator(".plot:has(.running)");
  const edge = row.locator(".edge-blur.left");
  const right = row.locator(".edge-blur.right");
  await expect(right).toHaveCSS("pointer-events", "none");
  await expect(right).toHaveCSS("mask-image", /to left/);
  await expect(edge).toHaveCSS("pointer-events", "none");
  await expect(edge).toHaveCSS("mask-image", /linear-gradient/);
  const bounds = await edge.boundingBox();
  expect(bounds!.width).toBeGreaterThan(40);
  await running.focus();
  await expect(chart.locator(".tip")).toContainText("12/12 13:30 – 预计 01:30");
  await running.press("Escape");
  await expect(chart.locator(".tip")).toHaveCount(0);
  const width = async () =>
    running.evaluate(
      (el) =>
        el.getBoundingClientRect().width /
        el.parentElement!.getBoundingClientRect().width,
    );
  expect(await width()).toBeCloseTo(10.5 / 12, 2);
  await expect(chart.locator(".bar.cancel")).toHaveCount(0);
  await chart.getByRole("button", { name: "24 小时" }).click();
  await expect(chart.locator(".bar.cancel")).toHaveCount(1);
  await expect(running).not.toHaveClass(/cut/);
  const shifted = await edge.boundingBox();
  const plot = await chart.locator(".plot:has(.running)").boundingBox();
  expect(shifted!.width).toBeCloseTo(bounds!.width, 1);
  expect(shifted!.x - plot!.x).toBeCloseTo(-2, 1);
  const end = await right.boundingBox();
  expect(end!.width).toBeCloseTo(shifted!.width, 1);
  expect(end!.x + end!.width - plot!.x - plot!.width).toBeCloseTo(2, 1);
  expect(await width()).toBeCloseTo(12 / 24, 2);
  await chart.getByRole("button", { name: "6 小时", exact: true }).click();
  await expect(chart.locator(".bar.cancel")).toHaveCount(0);
  await data.update({ minutes: 300 });
  await expect(running).toHaveClass(/beyond/);
  expect(data.reads()).toBe(1);
  await data.update({ state: "PAUSE" });
  await expect(chart.locator(".bar.paused")).toHaveCount(1);
  await expect(chart.locator(".estimate")).toHaveCount(0);
  await data.update({ online: false });
  await expect(chart.locator(".bar.unknown")).toHaveAccessibleName(
    /待确认.*最后记录 00:29/,
  );
  await data.update({ online: true, state: "RUNNING", task: "另一个任务" });
  await expect(chart.locator(".bar.unknown, .bar.running")).toHaveCount(0);
  await expect(chart.locator(".lane").first()).toContainText("等待任务记录");
});

test("touch details include adjacent tiny jobs and fit narrow dark screens", async ({
  browser,
}) => {
  const page = await browser.newPage({
    viewport: { width: 320, height: 760 },
    hasTouch: true,
    isMobile: true,
    colorScheme: "dark",
    timezoneId: "Asia/Taipei",
  });
  await scenario(page);
  await page.goto("/");
  const lane = page.locator(".gantt .lane").last();
  await lane.locator(".tiny").last().focus();
  await expect(lane.locator(".tip")).toContainText("相片一");
  await expect(lane.locator(".tip")).toContainText("相片二");
  const rect = (await lane.locator(".tip").boundingBox())!;
  expect(rect.x).toBeGreaterThanOrEqual(0);
  expect(rect.x + rect.width).toBeLessThanOrEqual(320);
  await lane.locator(".tiny").last().tap();
  await expect(page.getByRole("dialog")).toHaveAccessibleName(
    "历史任务详情 · 相片一",
  );
  await expect(page.getByRole("dialog")).toContainText("image/jpeg");
  await expect(lane.locator(".tip")).toHaveCount(0);
  expect(await page.evaluate(() => document.body.scrollWidth)).toBe(320);
  await page.close();
});

test("timeline errors can be retried without losing cards; no invented intervals", async ({
  page,
}) => {
  let failed = true;
  await page.route("**/api/v1/print-timeline?days=7", (r) =>
    failed ? r.fulfill({ status: 503 }) : r.fulfill({ json: { items: [] } }),
  );
  await page.goto("/");
  const chart = page.locator(".gantt");
  await expect(chart.getByRole("status")).toContainText("暂时无法加载");
  await expect(page.locator(".device")).toHaveCount(1);
  failed = false;
  await chart.getByRole("button", { name: "重试" }).click();
  await expect(chart.locator(".lane").nth(1)).toContainText("暂无任务");
  await expect(chart.getByRole("status")).toHaveCount(0);
  await expect(chart.locator(".bar")).toHaveCount(0);
});

test("short cancelled jobs use empty space without intercepting calibration", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1237, height: 777 });
  await scenario(page);
  const items = [
    {
      id: 1,
      device: "a1",
      first: now - 7200,
      ended: now - 6240,
      task: "短任务",
      state: "CANCELLED",
      open: false,
    },
    {
      id: 2,
      device: "x2d",
      first: now - 3600,
      ended: now - 3420,
      task: "极短任务",
      state: "CANCELLED",
      open: false,
    },
    {
      id: 3,
      device: "x2d",
      first: now - 3360,
      ended: now - 60,
      task: "校准",
      calibration: true,
      state: "FINISH",
      open: false,
    },
  ];
  await page.route("**/api/v1/print-timeline?days=7", (r) =>
    r.fulfill({ json: { items } }),
  );
  await page.goto("/");
  const tip = page.locator(".gantt .tip");
  const cancelled = page.locator(".bar.cancel");
  await expect(cancelled).toHaveCount(2);
  for (const bar of await cancelled.all()) {
    const { x, y, height, width } = (await bar.boundingBox())!;
    for (const offset of [-9, width / 2]) {
      await page.mouse.move(x + offset, y + height / 2);
      await expect(tip).toContainText("已取消");
    }
  }
  const green = (await page.locator(".bar.done").boundingBox())!;
  await page.mouse.move(green.x + 3, green.y + 13);
  await expect(tip).toContainText("自动校准");
  await cancelled.last().hover();
  await expect(tip).toContainText("极短任务");
  await page.mouse.move(green.x - 25, green.y + 13);
  await expect(tip).toHaveCount(0);
});

test("moving inside an already highlighted bar recovers its tooltip without re-entry", async ({
  page,
}) => {
  await scenario(page);
  await page.goto("/");
  const bar = page.locator(".bar.cancel");
  await page.getByRole("button", { name: "24 小时" }).click();
  const box = (await bar.boundingBox())!;
  await page.mouse.move(box.x + 3, box.y + 10);
  const tip = page.locator(".gantt .tip");
  await expect(tip).toContainText("取消任务");
  await page.keyboard.press("Escape");
  await expect(tip).toHaveCount(0);
  await page.mouse.move(box.x + 4, box.y + 10);
  await expect(tip).toContainText("取消任务");
});

test("queue attaches to the ETA or now, follows order across midnight and waits on unknowns", async ({
  page,
}) => {
  const { update, reads } = await scenario(page);
  await page.goto("/");
  const lane = page.locator(".gantt .lane").first();
  const queued = lane.locator(".bar.queued");
  const items = [
    { id: 10, task: "底座", seconds: 1800, record: 22, plate: 1 },
    { id: 11, task: "上盖", seconds: 7200, record: 23, plate: 1 },
  ];
  const printQueue = { revision: 11, items };
  await expect(lane.locator(".bar.running")).toBeVisible();
  await update({ printQueue });
  await expect(queued).toHaveCount(2);
  await expect(queued.first()).toHaveAccessibleName(
    /底座.*排队中.*第 1 项.*01:30 – 02:00/,
  );
  await expect(queued.last()).toHaveAccessibleName(/上盖.*02:00 – 04:00/);
  async function checkEdges() {
    // Sample a single frame, even while the overview is sliding into view.
    const { join, start, running } = await lane.evaluate((row) => {
      const [a, b] = Array.from(row.querySelectorAll(".bar.queued"), (el) =>
        el.getBoundingClientRect(),
      );
      const current = row
        .querySelector(".bar.running")
        ?.getBoundingClientRect();
      const marker = document
        .querySelector(".gantt .axis b")!
        .getBoundingClientRect();
      return {
        join: Math.abs(a.right - b.left),
        start: Math.abs(
          (current?.right ?? marker.left + marker.width / 2) - a.left,
        ),
        running: !!current,
      };
    });
    expect(join).toBeLessThan(0.2);
    expect(start).toBeLessThan(running ? 0.2 : 1);
  }
  await checkEdges();
  await queued.first().hover();
  await expect(page.locator(".tip")).toHaveCount(1);
  await expect(page.locator(".tip")).toContainText("底座");
  await update({
    minutes: 42,
    printQueue: { revision: 12, items: [items[1], items[0]] },
  });
  await expect(queued.first()).toHaveAccessibleName(/上盖.*01:12 – 03:12/);
  await checkEdges();
  expect(reads()).toBe(1);
  await update({ state: "PAUSE" });
  await expect(queued).toHaveCount(0);
  await expect(lane).toContainText("2 项时间待定");
  await update({ state: "RUNNING", minutes: null });
  await expect(queued).toHaveCount(0);
  await update({ online: false });
  await expect(queued).toHaveCount(0);
  await update({ online: true, state: "IDLE" });
  await expect(queued).toHaveCount(2);
  await expect(queued.first()).toHaveAccessibleName(/00:30 – 02:30/);
  await checkEdges();
  await update({
    printQueue: {
      revision: 13,
      items: [{ ...items[0], seconds: null }, items[1]],
    },
  });
  await expect(queued).toHaveCount(0);
  await update({
    printQueue: {
      revision: 14,
      items: [{ ...items[0], review: true }, items[1]],
    },
  });
  await expect(queued).toHaveCount(0);
  await update({
    printQueue: {
      revision: 15,
      items: [{ ...items[0], seconds: 18 * 3600 }, items[1]],
    },
  });
  await expect(queued.first()).toHaveClass(/beyond/);
  await expect(lane).toContainText("另有 1 项排队");
  await page.getByRole("button", { name: "24 小时", exact: true }).click();
  await expect(queued.first()).toHaveAccessibleName(/18:30/);
  await update({ printQueue: { revision: 16, items: [] } });
  await expect(queued).toHaveCount(0);
  await expect(page.locator(".legend")).not.toContainText("排队中");
});

test("horizontal wheel pins all rows, leaves names still, and follows live time again on reset", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  const { update, reads } = await scenario(page);
  await page.goto("/");
  const chart = page.locator(".gantt");
  const axis = chart.locator(".axis");
  const marker = axis.locator("b");
  await expect(marker).toBeVisible();
  const left = async () =>
    chart
      .locator(".who")
      .evaluateAll((els) => els.map((e) => e.getBoundingClientRect().x));
  const initial = await left();
  const box = (await axis.boundingBox())!;
  const origin = (await marker.boundingBox())!.x;
  await page.mouse.move(box.x + box.width / 2, box.y + 12);
  await page.mouse.wheel(-box.width * 0.55, 0);
  await expect(marker).toHaveCount(0);
  await expect(chart.locator(".cursor")).toHaveCount(0);
  await expect(chart.locator(".dates")).toHaveText("12/12");
  await expect(chart.locator(".bar.cancel")).toHaveCount(1);
  expect(await left()).toEqual(initial);
  const position = async () =>
    (await chart.locator(".bar.cancel").boundingBox())!.x;
  const x = await position();
  await update({ minutes: 700 });
  await expect(page.locator(".device").first()).toContainText("12:10");
  expect(await position()).toBeCloseTo(x, 1);
  expect(reads()).toBe(1);
  await update({ minutes: 60 });
  await chart.getByLabel("回到现在", { exact: true }).click();
  await expect(marker).toBeVisible();
  expect((await marker.boundingBox())!.x).toBeCloseTo(origin, 0);
  await expect(chart.locator(".bar.cancel")).toHaveCount(0);
  expect(await page.evaluate(() => window.scrollX)).toBe(0);
  await page.mouse.move(box.x + 20, box.y + 15);
  await page.keyboard.down("Shift");
  await page.mouse.wheel(0, -box.width * 0.6);
  await page.keyboard.up("Shift");
  await expect(chart.locator(".bar.cancel")).toHaveCount(1);
  expect(await left()).toEqual(initial);
});
test("dragging a task pans instead of clicking; keyboard and range buttons work at the edges", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await scenario(page);
  await page.goto("/");
  const chart = page.locator(".gantt");
  const bar = chart.locator(".bar.running");
  const box = (await bar.boundingBox())!;
  await page.mouse.move(box.x + 20, box.y + 12);
  await expect(chart.locator(".tip")).toBeVisible();
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.75, box.y + 12, { steps: 10 });
  await page.mouse.up();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(chart.locator(".bar.cancel")).toBeVisible();
  await expect(chart.locator(".tip")).toHaveCount(0);
  await expect(page).toHaveURL(/\/$/);
  const scroll = chart.locator(".time-scroll");
  await scroll.press("ArrowLeft");
  const older = chart.getByLabel("查看更早");
  for (let i = 0; i < 3 && (await older.isEnabled()); i++) await older.click();
  await expect(older).toBeDisabled();
  await expect(chart.locator(".axis b")).toHaveCount(0);
  await chart.getByLabel("6 小时", { exact: true }).click();
  await expect(chart.locator(".axis b")).toHaveCount(0);
  await scroll.press("Home");
  await expect(chart.locator(".axis b")).toBeVisible();
  await scroll.press("ArrowRight");
  await expect(chart.locator(".today")).toHaveClass(/away/);
  await chart.getByLabel("查看更晚").click();
  await chart.getByLabel("回到现在", { exact: true }).click();
  await expect(chart.locator(".today")).not.toHaveClass(/away/);
  await chart.locator(".who").first().click();
  await expect(page).toHaveURL(/#a1$/);
});
test("can scroll through an ongoing forecast and beyond the first queued plate", async ({
  page,
}) => {
  const { update } = await scenario(page);
  await page.goto("/");
  const chart = page.locator(".gantt");
  await chart.getByLabel("6 小时", { exact: true }).click();
  const task = {
    record: 1,
    task: "未来的任务",
    seconds: 9 * 3600,
    id: 1,
    plate: 1,
  };
  await update({
    minutes: 420,
    printQueue: {
      revision: 2,
      items: [task, { ...task, id: 2, seconds: 7200, task: "末项" }],
    },
  });
  await expect(chart.locator(".bar.running.beyond")).toBeVisible();
  const later = chart.getByLabel("查看更晚");
  await later.click();
  await later.click();
  await expect(chart.locator(".cursor")).toHaveCount(0);
  await expect(chart.locator(".bar.running.cut .estimate")).toHaveCSS(
    "width",
    /px/,
  );
  // The cursor leaves the window before the queued plate scrolls into view.
  const lane = chart.locator(".lane").first();
  await expect(lane.locator(".bar.queued").first()).toBeVisible();
  const [running, queued] = await lane
    .locator(".bar")
    .evaluateAll((els) => els.map((el) => el.getBoundingClientRect()));
  expect(Math.abs(running.right - queued.x)).toBeLessThan(0.2);
  for (let i = 0; i < 9 && (await later.isEnabled()); i++) await later.click();
  await expect(later).toBeDisabled();
  await expect(chart.locator(".bar.running")).toHaveCount(0);
  await expect(chart.locator(".bar.queued.cut")).toHaveCount(1);
  await expect(chart.locator(".bar.queued").last()).toHaveAccessibleName(
    /末项.*第 2 项/,
  );
  await expect(chart.locator(".dates")).toHaveText("12/13");
});
test("a horizontal touch swipe pans the timeline on a narrow screen", async ({
  browser,
}) => {
  const page = await browser.newPage({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    reducedMotion: "reduce",
    timezoneId: "Asia/Taipei",
  });
  try {
    await scenario(page);
    await page.goto("/");
    const chart = page.locator(".gantt");
    await expect(chart.locator(".axis b")).toBeVisible();
    const cdp = await page.context().newCDPSession(page);
    const box = (await chart
      .locator(".lane")
      .first()
      .locator(".plot")
      .boundingBox())!;
    for (let i = 0; i <= 9; i++) {
      await cdp.send("Input.dispatchTouchEvent", {
        type: i ? "touchMove" : "touchStart",
        touchPoints: [{ x: box.x + 10 + i * box.width * 0.092, y: box.y + 13 }],
      });
    }
    // A tap during a native fling may only stop scrolling. Wait for the
    // actual end of this gesture before checking the separate button action.
    const swipe = await chart.locator(".time-scroll").evaluateHandle((el) => ({
      settled: new Promise<void>((resolve) =>
        el.addEventListener("scrollend", () => resolve(), { once: true }),
      ),
    }));
    await cdp.send("Input.dispatchTouchEvent", {
      type: "touchEnd",
      touchPoints: [],
    });
    await swipe.evaluate(({ settled }) => settled);
    await swipe.dispose();
    await expect(chart.locator(".today")).toHaveClass(/away/);
    await expect(chart.locator(".axis b")).toHaveCount(0);
    await expect(chart.locator(".tip")).toHaveCount(0);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBe(390);
    await chart.getByLabel("回到现在", { exact: true }).tap();
    await expect(chart.locator(".axis b")).toBeVisible();
  } finally {
    await page.close();
  }
});

test("older history is reachable without reloading; clipping keeps the chart height and focus stable", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  const { update } = await scenario(page);
  let reads = 0;
  await page.route("**/api/v1/print-timeline?days=7", (r) => {
    reads++;
    return r.fulfill({
      json: {
        items: [
          {
            id: 61,
            device: "a1",
            open: false,
            state: "FINISH",
            task: "前天的作业",
            first: now - 49 * 3600,
            ended: now - 48 * 3600,
          },
        ],
      },
    });
  });
  await page.goto("/");
  const chart = page.locator(".gantt");
  await expect(chart.locator(".axis b")).toBeVisible();
  await update({
    printQueue: {
      revision: 1,
      items: [{ id: 1, task: "短队列", seconds: 960, record: 5, plate: 1 }],
    },
  });
  await expect(chart.locator(".bar.queued")).toHaveCount(1);
  const height = async () => (await chart.boundingBox())!.height;
  const before = await height();
  const earlier = chart.getByLabel("查看更早");
  for (let i = 0; i < 12 && (await earlier.isEnabled()); i++)
    await earlier.click();
  await expect(earlier).toBeDisabled();
  await expect(chart.locator(".bar.done")).toHaveAccessibleName(/前天的作业/);
  await expect(chart.locator(".dates")).toHaveText("12/10 – 12/11");
  expect(await height()).toBe(before);
  await chart.locator(".bar.done").focus();
  await expect(chart.locator(".tip")).toContainText("前天的作业");
  expect(reads).toBe(1);
});
test("timeline history is bounded and defaults to one day", async ({
  request,
}) => {
  for (const suffix of ["", "?days=7", "?days=1"])
    expect(
      (await request.get("/api/v1/print-timeline" + suffix)).ok(),
    ).toBeTruthy();
  for (const days of [0, 8])
    expect(
      (await request.get("/api/v1/print-timeline?days=" + days)).status(),
    ).toBe(422);
});

test("navigation eases, accumulates rapid clicks and restores live tracking", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.clock.install({ time: now * 1000 });
  await page.clock.pauseAt(now * 1000 + 10000);
  await scenario(page);
  await page.goto("/");
  await page.clock.runFor(400); // Let the silent event stream fall back to a GET.
  await expect(page.locator(".bar.running")).toBeVisible();
  const scroll = page.locator(".time-scroll");
  const position = () => scroll.evaluate((el) => el.scrollLeft);
  const home = await position();
  const width = await page.locator(".axis").evaluate((el) => el.clientWidth);
  const earlier = page.getByLabel("查看更早");
  await earlier.dispatchEvent("click");
  await page.clock.runFor(80);
  const mid = await position();
  expect(mid).toBeLessThan(home);
  expect(mid).toBeGreaterThan(home - width / 3);
  await earlier.dispatchEvent("click");
  expect(await position()).toBe(mid);
  await page.clock.runFor(320);
  const end = await position();
  expect(Math.abs(home - end - (2 * width) / 3)).toBeLessThan(2);
  await page.locator(".today").dispatchEvent("click");
  await page.clock.runFor(80);
  expect(await position()).toBeGreaterThan(end);
  expect(await position()).toBeLessThan(home);
  await page.clock.runFor(320);
  expect(await position()).toBe(home);
  await expect(page.locator(".today")).not.toHaveClass(/away/);
});

test("forecast and queued bars open their own live details without changing the view", async ({
  page,
}) => {
  await page.clock.setFixedTime(now * 1000);
  const { update } = await scenario(page);
  await page.goto("/");
  const chart = page.locator(".gantt");
  const current = chart.locator(".bar.running");
  const x = (await current.boundingBox())!;
  await page.mouse.click(x.x + x.width - 10, x.y + 12);
  const modal = page.getByRole("dialog");
  await expect(modal).toHaveAccessibleName("当前任务详情 · 长任务");
  await expect(chart.locator(".tip")).toHaveCount(0);
  await update({ progress: 84 });
  await expect(modal).toContainText("84%");
  await page.keyboard.press("Escape");
  await expect(current).toBeFocused();
  const plan = [
    { id: 85, record: null, task: "队列文件", seconds: 1800, plate: 1 },
    { id: 86, record: 5, task: "历史重打", seconds: 1200, plate: 2 },
  ];
  const requests: string[] = [];
  await page.route(
    /\/api\/v1\/(devices\/a1\/queue\/85|print-history\/5\/archive)$/,
    (r) => {
      requests.push(new URL(r.request().url()).pathname);
      return r.fulfill({
        json: {
          filename: "底座.3mf",
          plate: 1,
          size: 400,
          cover: false,
          slice: {
            nozzles: [{ diameter: 0.2 }],
            bed: "纹理 PEI 打印板",
            filaments: [{ id: 1, bedTemperature: 65 }],
          },
        },
      });
    },
  );
  await update({ printQueue: { revision: 12, items: plan } });
  const queued = chart.locator(".bar.queued");
  await queued.first().press("Enter");
  await expect(modal).toHaveAccessibleName("排队任务详情 · 队列文件");
  await expect(modal).toContainText("底座.3mf");
  await expect(modal.locator(".facts")).toContainText("0.2 mm");
  await expect(modal.locator(".facts")).toContainText("65°C");
  await update({ printQueue: { revision: 13, items: plan.slice().reverse() } });
  await expect(modal).toContainText("第 2 / 2 项");
  await expect(modal).toHaveAccessibleName("排队任务详情 · 队列文件");
  await page.keyboard.press("Escape");
  await queued.first().click();
  await expect(modal).toHaveAccessibleName("排队任务详情 · 历史重打");
  await expect(modal).toContainText("底座.3mf");
  // Plate 1 metadata cannot describe the reprint queued for plate 2.
  await expect(modal.locator(".facts")).not.toContainText("65°C");
  expect(requests).toEqual([
    "/api/v1/devices/a1/queue/85",
    "/api/v1/print-history/5/archive",
  ]);
  await update({ printQueue: { revision: 14, items: [] } });
  await expect(modal).toContainText("已不在当前队列中");
  await page.keyboard.press("Escape");
  await expect(page).toHaveURL(/\/$/);
});

test("history uses the exact ID across pages, can retry and keeps timeline position", async ({
  page,
}) => {
  const { update } = await scenario(page);
  let retries = 0;
  await page.route("**/api/v1/print-history/7", (r) =>
    ++retries === 1
      ? r.fulfill({ status: 503 })
      : r.fulfill({
          json: {
            id: 7,
            device: "x2d",
            printer: "Bambu Lab X2D",
            task: "取消任务",
            state: "CANCELLED",
            first: now - 16 * 3600,
            ended: now - 14 * 3600,
            errors: ["测试异常"],
            layers: 20,
            layer: 3,
          },
        }),
  );
  await page.goto("/");
  await page.getByLabel("24 小时", { exact: true }).click();
  const bar = page.locator(".bar.cancel");
  const before = await bar.boundingBox();
  await bar.click();
  const modal = page.getByRole("dialog");
  await modal.getByRole("button", { name: "重试" }).click();
  await expect(modal).toHaveAccessibleName("历史任务详情 · 取消任务");
  await expect(modal).toContainText("测试异常");
  await expect(modal).toContainText("3 / 20 层");
  await page.keyboard.press("Escape");
  await expect(bar).toBeFocused();
  expect(await bar.boundingBox()).toEqual(before);
  await page.locator(".bar.done").first().press("Space");
  await expect(modal).toHaveAccessibleName("历史任务详情 · 自动校准");
  await expect(modal.locator(".job")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await page.locator(".bar.running").click();
  await expect(modal).toHaveAccessibleName("当前任务详情 · 长任务");
  await update({ jobId: "next-job", progress: 3 });
  await expect(modal).toHaveAccessibleName("历史任务详情 · 长任务");
  await expect(modal).not.toContainText("3%");
});
