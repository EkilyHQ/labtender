import { test, expect } from "@playwright/test";
for (const width of [320, 1440])
  test(
    "opening task dialogs leaves live and previous cards in place " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 850 });
      await page.goto("/#a1");
      const list = page.locator(".task-list");
      const rows = list.locator("ul > li.task-card");
      await expect(rows).toHaveCount(4);
      await expect(list).toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
      await expect(list).toHaveCSS("box-shadow", "none");
      await expect(list.locator(".period").first()).toHaveText("现在");
      await expect(list.locator(".history-line time")).toHaveCount(0);
      const dot = rows.nth(1).locator(".time-dot");
      await dot.focus();
      await expect(dot.getByRole("tooltip")).toContainText(/\d{2}:\d{2}/);
      await dot.press("Escape");
      await expect(dot.getByRole("tooltip")).toHaveCount(0);
      await expect(rows.first()).toContainText("Gridfinity");
      await expect(rows.nth(1)).toContainText("收纳盒底座");
      const failed = rows.nth(2);
      await expect(failed.locator(".more")).toBeHidden();
      const summary = failed.locator(".history-line");
      await summary.hover();
      const geometry = () =>
        summary.evaluate((el) => {
          const row = el.getBoundingClientRect();
          return [
            row.height,
            ...[".name", ".result", ".arrow"].flatMap((sel) => {
              const r = el.querySelector(sel)!.getBoundingClientRect();
              return [r.left - row.left, r.top - row.top, r.width, r.height];
            }),
          ];
        });
      const initial = await geometry();
      const corner = await failed.evaluate(
        (el) => getComputedStyle(el).borderTopLeftRadius,
      );
      expect(corner).not.toBe("0px");
      await expect(summary).toHaveCSS("border-bottom-left-radius", corner);
      await summary.click();
      await expect(failed.locator(".more")).toContainText("打印失败");
      await expect(failed.getByRole("dialog")).toContainText("首次记录");
      await expect(failed.getByRole("dialog")).toHaveCount(1);
      expect(await geometry()).toEqual(initial);
      await expect(summary).toHaveCSS("border-top-left-radius", corner);
      const boxes = await rows.evaluateAll((nodes) =>
        nodes.map((node) => {
          const { top, bottom } = node.getBoundingClientRect();
          return { top, bottom };
        }),
      );
      for (let i = 1; i < boxes.length; i++)
        expect(boxes[i].top - boxes[i - 1].bottom).toBeGreaterThanOrEqual(10);
      expect(
        await page.evaluate(() => document.body.scrollWidth),
      ).toBeLessThanOrEqual(width);
      await page.keyboard.press("Escape");
      await expect(page.getByRole("dialog")).toHaveCount(0);
      await expect(summary).toBeFocused();
      expect(await geometry()).toEqual(initial);
      await page.goto("/#x2d");
      await expect(rows).toHaveCount(1);
      await expect(rows.first()).toContainText("线材架");
    },
  );
test("history outage preserves live task and retries", async ({ page }) => {
  await page.route("**/print-history?*", (r) => r.fulfill({ status: 503 }));
  await page.goto("/#a1");
  await expect(page.locator(".task-list [role=alert]")).toBeVisible();
  await expect(page.locator(".task-line")).toBeVisible();
  await page.unroute("**/print-history?*");
  await page.locator(".task-list [role=alert] button").click();
  await expect(page.locator(".past")).toHaveCount(3);
});

test("saved slices load only for a selected print and offer the original", async ({
  page,
}) => {
  let reads = 0;
  await page.route("**/print-history?*", async (route) => {
    const data = await (await route.fetch()).json();
    for (const row of data.items) row.archived = true;
    await route.fulfill({ json: data });
  });
  await page.route("**/print-history/*/archive**", async (route) => {
    const part = route.request().url().split("/archive")[1];
    if (!part) reads++;
    if (part === "/download")
      return route.fulfill({
        headers: {
          "Content-Disposition":
            "attachment; filename*=UTF-8''" +
            encodeURIComponent("收纳盒底座.gcode.3mf"),
        },
        body: "test",
      });
    await route.fulfill({
      response: await route.fetch({
        url: new URL("/api/v1/devices/a1/job/sample" + part, page.url()).href,
      }),
    });
  });
  await page.goto("/#a1");
  await page.locator("button.task-line").click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  const first = page.locator(".past").first();
  await expect(first).toBeVisible();
  expect(reads).toBe(0);
  await first.locator(".history-line").click();
  await expect(first.locator("canvas.geometry[data-ready=true]")).toBeVisible();
  await expect(first.getByLabel("预览层")).toHaveValue("200");
  const download = page.waitForEvent("download");
  await first.getByRole("link", { name: "下载原文件" }).click();
  expect((await download).suggestedFilename()).toBe("收纳盒底座.gcode.3mf");
  expect(reads).toBe(1);
  const original = await first.locator("a[download]").getAttribute("href");
  await page.keyboard.press("Escape");
  await expect(first.locator(".history-line")).toBeFocused();
  const second = page.locator(".past").nth(1);
  await second.locator(".history-line").click();
  await expect(first.locator(".job")).toHaveCount(0);
  await expect(page.getByRole("dialog")).toHaveCount(1);
  await expect(
    second.locator("canvas.geometry[data-ready=true]"),
  ).toBeVisible();
  await expect(second.locator("a[download]")).not.toHaveAttribute(
    "href",
    original!,
  );
  await expect(second.locator(".history-line")).toBeInViewport({ ratio: 1 });
  await expect
    .poll(() =>
      second
        .locator(".history-line")
        .evaluate(
          (el) =>
            el.getBoundingClientRect().top >=
            document.querySelector(".printer-head")!.getBoundingClientRect()
              .bottom,
        ),
    )
    .toBe(true);
  await expect(page.locator(".task-line + dialog")).toHaveCount(0);
  expect(reads).toBe(2);
  await page.setViewportSize({ width: 320, height: 760 });
  expect(await page.evaluate(() => document.body.scrollWidth)).toBe(320);
  await second.getByRole("button", { name: "全屏预览" }).click();
  await expect(second.locator(".job.large")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(second.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(second.locator(".history-line")).toBeFocused();
  await expect(page.locator(".past .job")).toHaveCount(0);
});
