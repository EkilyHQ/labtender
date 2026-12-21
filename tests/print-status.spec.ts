import { expect, test } from "@playwright/test";
test("requested pause is neutral across navigation, hardware alerts remain visible", async ({
  page,
}) => {
  let alert = false;
  await page.route("**/api/v1/events*", (r) => r.abort());
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    const p = data.devices[0];
    Object.assign(p, {
      state: "PAUSE",
      pauseReason: "gcode",
      statusCode: "0x03008013",
      errors: alert ? ["挤出阻力异常 · HMS 03000900-00020002"] : [],
    });
    p.readings.phase = "G-code 暂停";
    await r.fulfill({ json: data });
  });
  await page.goto("/");
  const card = page.locator(".device").first();
  const side = page.locator(".entry").first();
  await expect(card.locator(".badge.neutral")).toHaveText("G-code 暂停");
  await expect(side.locator("i.neutral")).toHaveCount(1);
  await expect(side).toContainText("68%");
  await expect(page.locator(".summary")).toContainText("0 需关注");
  await expect(card.locator(".error")).toHaveCount(0);
  await card.click();
  await expect(page.locator(".printer-head .badge.neutral")).toHaveText(
    "G-code 暂停",
  );
  await expect(page.locator(".task-line")).toContainText("68%");
  await expect(page.locator(".printer-page .device-alert")).toHaveCount(0);
  await expect(page.locator(".readings")).not.toContainText("G-code 暂停");
  alert = true;
  await page.reload();
  await expect(page.locator(".printer-page .device-alert")).toContainText(
    "挤出阻力异常",
  );
  await expect(side.locator("i.attention")).toHaveCount(1);
  await page.getByLabel("返回总览").click();
  await expect(page.locator(".summary")).toContainText("1 需关注");
});

test("cancelled job shows last pause without a failure banner", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 810 });
  await page.route("**/api/v1/events*", (r) => r.abort());
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    Object.assign(data.devices[0], {
      state: "CANCELLED",
      errors: [],
      statusCode: "0x0300400C",
    });
    await r.fulfill({ json: data });
  });
  await page.route("**/print-history?*", (r) =>
    r.fulfill({
      json: {
        items: [
          {
            id: 3,
            task: "示例",
            state: "CANCELLED",
            open: false,
            progress: 60,
            layer: 13,
            layers: 22,
            first: 200,
            seen: 500,
            ended: 500,
            errors: [],
            lastPause: {
              at: 350,
              reason: "manual",
              layer: 10,
              code: "0x03008001",
            },
          },
        ],
      },
    }),
  );
  await page.goto("/#a1");
  await expect(page.locator(".printer-head .badge")).toHaveText("已取消");
  await expect(page.locator(".task-list .result")).toContainText("已取消");
  await page.locator(".past .history-line").click();
  await expect(page.locator(".last-pause")).toContainText(
    "手动暂停 · 第 10 层",
  );
  await expect(page.locator(".error")).toHaveCount(0);
  expect(await page.evaluate(() => document.body.scrollWidth)).toBe(320);
});

for (const width of [1340, 390]) {
  test(`overview reports each terminal outcome once at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 910 });
    await page.route("**/api/v1/events*", (r) => r.abort());
    let state = "CANCELLED";
    let errors: string[] = [];
    await page.route("**/api/v1/overview", async (r) => {
      const data = await (await r.fetch()).json();
      Object.assign(data.devices[0], {
        state,
        errors,
        temperatures: { nozzle: [208, 0], bed: [65, 0] },
      });
      delete data.devices[0].jobId;
      await r.fulfill({ json: data });
    });
    await page.goto("/");
    const card = page.locator(".device").first();
    await expect(page.locator(".summary")).toBeVisible();
    await expect(card).toHaveCount(0);
    await expect(page.locator(".summary")).toContainText("0 需关注");
    errors = ["挤出阻力异常 · HMS 03000900-00020002"];
    await page.reload();
    await expect(card.locator(".error")).toHaveText(errors[0]);
    await expect(card.locator(".badge.warn")).toHaveText("已取消");
    state = "FAILED";
    errors = ["打印失败，请检查打印机"];
    await page.reload();
    await expect(card.locator(".badge.warn")).toHaveText("打印失败");
    await expect(card.locator(".error, .placeholder, .progress")).toHaveCount(
      0,
    );
    await expect(page.locator(".summary")).toContainText("1 需关注");
    errors.push("打印错误 · 0x0BCD7654");
    await page.reload();
    await expect(card.locator(".error")).toHaveText(errors[1]);
    await card.click();
    await expect(page.locator(".printer-page .device-alert")).toHaveText(
      errors[1],
    );
  });
}

test("a late cancellation refreshes the same history entry without a reload", async ({
  page,
}) => {
  await page.addInitScript(() => {
    class TestEvents extends EventTarget {
      onmessage: ((event: MessageEvent) => void) | null = null;
      constructor() {
        super();
        window.addEventListener("test-report", (event) =>
          this.onmessage?.(
            new MessageEvent("message", {
              data: (event as CustomEvent).detail,
            }),
          ),
        );
      }
    }
    Object.defineProperty(window, "EventSource", { value: TestEvents });
  });
  let cancelled = false;
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    Object.assign(data.devices[0], {
      state: cancelled ? "CANCELLED" : "FAILED",
      errors: cancelled ? [] : ["打印失败，请检查打印机"],
    });
    await r.fulfill({ json: data });
  });
  await page.route("**/print-history?*", (r) =>
    r.fulfill({
      json: {
        items: [
          {
            id: 1,
            task: "示例",
            state: cancelled ? "CANCELLED" : "FAILED",
            open: false,
            first: 100,
            seen: 200,
            ended: 200,
            progress: 53,
            errors: [],
          },
        ],
      },
    }),
  );
  await page.goto("/#a1");
  const past = page.locator(".past");
  await expect(past.locator(".result")).toContainText("失败");
  await past.locator(".history-line").click();
  cancelled = true;
  await page.evaluate(async () => {
    const detail = await (await fetch("/api/v1/overview")).text();
    dispatchEvent(new CustomEvent("test-report", { detail }));
  });
  await expect(page.locator(".printer-head .badge.neutral")).toHaveText(
    "已取消",
  );
  await expect(past.locator(".result")).toContainText("已取消 · 53%", {
    timeout: 3000,
  });
  await expect(past).toHaveCount(1);
  await expect(past.getByRole("dialog")).toContainText("已取消 · 53%");
});

test("system calibration keeps progress and HMS without print-only information", async ({
  page,
}) => {
  let done = false;
  const errors = [
    "Y 轴共振频率偏低，同步带可能松动 · HMS 03001100-00020001",
    "X 轴共振频率偏低，同步带可能松动 · HMS 03001000-00020001",
  ];
  const task = "auto_cali_for_user_param.gcode";
  await page.route("**/api/v1/events*", (r) => r.abort());
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    const p = data.devices.find((item: { id: string }) => item.id === "x2d");
    Object.assign(p, {
      state: done ? "FINISH" : "RUNNING",
      task,
      calibration: true,
      errors,
      layer: 0,
      layers: 0,
      progress: done ? 100 : 77,
      minutes: done ? 0 : 10,
    });
    await r.fulfill({ json: data });
  });
  await page.route("**/print-history?*", (r) =>
    r.fulfill({
      json: {
        items: done
          ? [
              {
                id: 11,
                task,
                calibration: true,
                open: false,
                state: "FINISH",
                first: 100,
                ended: 200,
                progress: 100,
                layer: 0,
                layers: 0,
                errors,
              },
            ]
          : [],
      },
    }),
  );
  await page.goto("/");
  const card = page.locator(".device").filter({ hasText: "Bambu Lab X2D" });
  await expect(card.locator(".badge")).toHaveText("校准中");
  await expect(card.locator(".layers,.speed-mode")).toHaveCount(0);
  await expect(page.locator(".entry").filter({ hasText: "X2D" })).toContainText(
    "校准中 77%",
  );
  await card.click();
  await expect(page.locator(".task-line")).toContainText("自动校准");
  await expect(page.locator(".task-line")).toContainText("77%");
  await expect(
    page.locator(".task-line .layers,.task-line .speed-mode"),
  ).toHaveCount(0);
  await expect(page.locator(".device-alert")).toHaveText(errors);
  await page.locator(".task-line").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("校准中 · 77%");
  await expect(dialog.locator(".error")).toHaveText(errors);
  await expect(dialog.locator(".job")).toHaveCount(0);
  await page.keyboard.press("Escape");
  done = true;
  await page.reload();
  await expect(page.locator(".printer-head .badge")).toHaveText("校准完成");
  await page.locator(".past .history-line").click();
  await expect(page.locator(".past")).toContainText("自动校准");
  await expect(page.locator(".past")).not.toContainText("最后层数");
  await expect(page.locator(".past .error")).toHaveText(errors);
});
test("timelapse storage warning leaves progress blue and never masks a fault", async ({
  page,
}) => {
  const data = await (await page.request.get("/api/v1/overview")).json();
  const warning = "无法录制延时摄影 · HMS 05000100-00030007";
  const fault = "挤出阻力异常 · HMS 03000900-00020002";
  const printer = data.devices[0];
  printer.errors = [warning];
  await page.route("**/api/v1/events*", (r) => r.abort());
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.goto("/");
  const card = page.locator("#overview-running .device").first();
  await expect(card).toHaveAttribute("data-tone", "printing");
  await expect(card.locator(".error")).toHaveCount(0);
  const badge = card.locator(".badge + .camera-warning");
  await expect(badge).toHaveAttribute("title", warning);
  await expect(badge).toHaveAccessibleName(warning);
  await expect(badge).toHaveCSS("background-color", "rgb(255, 241, 218)");
  await expect(page.locator(".entry").first()).toHaveAttribute(
    "data-tone",
    "printing",
  );
  await card.click();
  const notice = page.locator(".printer-page .device-alert").first();
  await expect(notice).toHaveCSS("background-color", "rgb(255, 241, 218)");
  await expect(page.locator(".printer-head .badge")).toHaveAttribute(
    "data-tone",
    "printing",
  );
  printer.errors.push(fault);
  await page.reload();
  await expect(page.locator(".printer-head .badge")).toHaveAttribute(
    "data-tone",
    "fault",
  );
  await expect(notice).toHaveCSS("background-color", "rgb(255, 241, 218)");
  await expect(page.locator(".device-alert").nth(1)).toHaveCSS(
    "background-color",
    "rgb(255, 234, 236)",
  );
  await page.getByLabel("返回总览").click();
  await expect(
    page.locator("#overview-attention .device .error").first(),
  ).toHaveText(fault);
});
