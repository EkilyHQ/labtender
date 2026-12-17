import { expect, test } from "@playwright/test";

test("task dialogs restore focus and preserve scroll position", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1268, height: 850 });
  let reads = 0;
  page.on("request", (req) => {
    if (req.url().endsWith("/job/sample")) reads++;
  });
  await page.goto("/#a1");
  const task = page.locator(".task-line");
  await expect(page.locator(".printer-head h1")).toHaveText("Bambu Lab A1");
  await expect(page.locator(".past")).toHaveCount(3);
  // Use the pointer directly. Playwright may center a locator before clicking
  // while the parent page is still sliding in.
  const rect = (await task.boundingBox())!;
  const initial = await page.evaluate(() => scrollY);
  await page.mouse.click(rect.x + 60, rect.y + 24);
  await expect(page.locator("canvas.geometry[data-ready=true]")).toBeVisible();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toHaveAccessibleName(/当前任务详情.*Gridfinity/);
  await expect(task).toHaveAttribute("aria-haspopup", "dialog");
  expect(reads).toBe(1);
  await page.mouse.click(8, 8);
  await expect(dialog).toHaveCount(0);
  await expect(task).toBeFocused();
  expect(await page.evaluate(() => scrollY)).toBe(initial);
  const past = page.locator(".history-line").first();
  await past.focus();
  await page.keyboard.press("Enter");
  await expect(dialog).toHaveAccessibleName(/历史任务详情.*收纳盒底座/);
  await page.keyboard.press("Escape");
  await expect(past).toBeFocused();
  await page.keyboard.press("Space");
  await expect(dialog).toHaveCount(1);
  await dialog.getByLabel("关闭").click();
  await expect(past).toBeFocused();
  await expect(page).toHaveURL(/#a1$/);
});

test("reopening across the first paint retains the slice viewer", async ({
  page,
}) => {
  await page.goto("/#a1");
  const retained = await page.locator(".task-line").evaluate(async (el) => {
    const frame = () => new Promise(requestAnimationFrame);
    const task = el as HTMLButtonElement;
    await frame();
    task.click();
    await Promise.resolve(); // Vue has mounted the viewer, before the next paint.
    const first = document.querySelector(".task-dialog .job");
    document.querySelector<HTMLButtonElement>(".task-dialog .close")?.click();
    await frame();
    task.click();
    await frame();
    return (
      first !== null && first === document.querySelector(".task-dialog .job")
    );
  });
  expect(retained).toBe(true);
  await expect(page.locator("canvas.geometry[data-ready=true]")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator(".task-dialog .job")).toHaveCount(0);
});

test("viewer zoom, grab, reset and dismissal stay in the printer", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1100, height: 800 });
  await page.goto("/#a1");
  const open = page.getByTitle("全屏查看");
  await open.click();
  const dialog = page.getByRole("dialog");
  const reset = dialog.getByLabel("还原画面");
  await dialog.getByLabel("放大", { exact: true }).click();
  await expect(reset).toHaveText("150%");
  await page.mouse.move(460, 350);
  await page.mouse.down();
  await page.mouse.move(540, 370, { steps: 4 });
  await page.mouse.up();
  const x = () =>
    dialog
      .locator(".picture")
      .evaluate((el) => new DOMMatrix(getComputedStyle(el).transform).m41);
  expect(await x()).toBeGreaterThan(40);
  await reset.click();
  await expect(reset).toHaveText("100%");
  await expect.poll(x).toBeCloseTo(0, 1);
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(page).toHaveURL(/#a1$/);
  await expect(open).toBeFocused();
  await open.click();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("narrow camera overlay stays interactive with reduced motion", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 320, height: 740 });
  await page.goto("/#x2d");
  await expect(page.locator(".camera-meta")).toBeVisible();
  const toolbar = page.locator(".camera-toolbar");
  await expect(toolbar).toHaveCSS("position", "absolute");
  await expect(toolbar).toHaveCSS("background-image", /linear-gradient/);
  await expect(toolbar).toHaveCSS("pointer-events", "none");
  await page.getByTitle("全屏查看").click();
  const dialog = page.getByRole("dialog");
  expect(await dialog.evaluate((el) => el.getAnimations().length)).toBe(0);
  await page.keyboard.press("=");
  await expect(dialog.getByLabel("还原画面")).toHaveText("150%");
  await page.keyboard.press("0");
  await expect(dialog.getByLabel("还原画面")).toHaveText("100%");
  await dialog.getByLabel("关闭").click();
  await expect(dialog).toBeHidden();
  await page.getByLabel("设备导航").click();
  await page.locator(".entry").first().click();
  await page.locator(".task-line").click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.locator(".job")).toBeVisible();
  await page.getByLabel("全屏预览").click();
  expect(
    await page.evaluate(
      () => document.elementFromPoint(20, 20)?.closest(".job.large") != null,
    ),
  ).toBe(true);
});

test("high contrast keeps camera text off the image", async ({ page }) => {
  await page.emulateMedia({ contrast: "more" });
  await page.setViewportSize({ width: 1268, height: 897 });
  await page.goto("/#x2d");
  const toolbar = page.locator(".camera-toolbar");
  await expect(toolbar).toHaveCSS("position", "static");
  await expect(toolbar).toHaveCSS("background-image", "none");
  await expect(toolbar.getByTitle("全屏查看")).toBeVisible();
});

test("two touch points zoom the same live viewer without scrolling the page", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/#a1");
  await page.getByTitle("全屏查看").click();
  const dialog = page.getByRole("dialog");
  await dialog.evaluate((el) =>
    Promise.all(el.getAnimations().map((a) => a.finished)),
  );
  const session = await page.context().newCDPSession(page);
  const pinch = (
    type: "touchStart" | "touchMove" | "touchEnd",
    delta: number,
  ) =>
    session.send("Input.dispatchTouchEvent", {
      type,
      touchPoints: delta
        ? [
            { x: 195 - delta, y: 400, id: 1 },
            { x: 195 + delta, y: 400, id: 2 },
          ]
        : [],
    });
  await pinch("touchStart", 50);
  await pinch("touchMove", 100);
  await pinch("touchEnd", 0);
  await expect(dialog.getByLabel("还原画面")).toHaveText("200%");
  expect(await page.evaluate(() => scrollY)).toBe(0);
});

test("task clock uses local calendar days across New Year", async ({
  page,
}) => {
  const data = await (await page.request.get("/api/v1/overview")).json();
  data.timestamp = await page.evaluate(
    () => new Date(2026, 11, 31, 23, 30).getTime() / 1000,
  );
  const a = data.devices.find((d: any) => d.id === "a1");
  Object.assign(a, {
    state: "RUNNING",
    minutes: 1500,
    nextPause: { layer: 180, minutes: 60 },
  });
  await page.addInitScript(() =>
    Object.defineProperty(window, "EventSource", { value: class {} }),
  );
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/job/sample/timeline", (r) =>
    r.fulfill({ json: { filaments: [], start: data.timestamp - 86400 } }),
  );
  await page.goto("/#a1");
  const line = page.locator(".task-line");
  await expect(line.locator("b + .remaining")).toBeVisible();
  await expect(line.locator(".task-time")).toContainText("昨天 23:30");
  await expect(line.locator(".task-time")).toContainText("后天 00:30");
  await expect(page.locator(".notice strong")).toContainText("明天 00:30");
});
