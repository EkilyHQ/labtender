import { expect, test } from "@playwright/test";
test("requested pause is neutral across navigation, hardware alerts remain visible", async ({
  page,
}) => {
  let alert = false;
  await page.route("**/api/v1/events", (r) => r.abort());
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
  await expect(page.locator(".task-list .error")).toHaveCount(0);
  await expect(page.locator(".readings")).not.toContainText("G-code 暂停");
  alert = true;
  await page.reload();
  await expect(page.locator(".task-list .error")).toContainText("挤出阻力异常");
  await expect(side.locator("i.attention")).toHaveCount(1);
  await page.getByLabel("返回总览").click();
  await expect(page.locator(".summary")).toContainText("1 需关注");
});

test("cancelled job shows last pause without a failure banner", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 810 });
  await page.route("**/api/v1/events", (r) => r.abort());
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
  await page.locator(".past summary").click();
  await expect(page.locator(".last-pause")).toContainText(
    "手动暂停 · 第 10 层",
  );
  await expect(page.locator(".error")).toHaveCount(0);
  expect(await page.evaluate(() => document.body.scrollWidth)).toBe(320);
});
