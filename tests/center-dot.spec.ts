import { test, expect } from "@playwright/test";
for (const width of [1360, 390])
  test("timeline " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 1100 });
    const data = await (await page.request.get("/api/v1/overview")).json();
    Object.assign(
      data.devices.find((x: any) => x.id === "a1"),
      { minutes: 42, progress: 54, nextPause: { layer: 150, minutes: 18 } },
    );
    await page.addInitScript(() => {
      Object.defineProperty(window, "EventSource", { value: class {} });
    });
    await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
    await page.route("**/job/sample/timeline", (r) =>
      r.fulfill({
        json: {
          start: data.timestamp - 3000,
          filaments: ["235D46", "F3B64B", "E86A78", "347BD6"].map(
            (color, i) => ({
              id: i + 1,
              color,
              type: "PLA Basic",
              slot: i,
              colorName: ["深绿", "琥珀黄", "珊瑚粉", "海蓝"][i],
            }),
          ),
          bands: [
            [0, 1],
            [0.18, 2],
            [0.27, 1],
            [0.42, 3],
            [0.6, 2],
            [0.74, 4],
            [0.9, 1],
          ],
        },
      }),
    );
    await page.goto("/#a1");
    await expect(page.locator(".past")).toHaveCount(3);
    await page.mouse.move(0, 0);
    await page.waitForTimeout(500);
    const area = page.locator(".chronology");
    if (process.env.PHASE)
      await area.screenshot({
        path:
          "artifacts/local-qa/line-end/" + process.env.PHASE + width + ".png",
      });
    if (process.env.PHASE !== "before") {
      for (const period of await area.locator(".period").all()) {
        const delta = await period.evaluate((el) => {
          const range = document.createRange();
          range.selectNodeContents(el.querySelector("span")!.firstChild!);
          const label = range.getBoundingClientRect();
          const card = el.nextElementSibling!.getBoundingClientRect();
          return Math.abs(
            label.left + label.width / 2 - card.left - card.width / 2,
          );
        });
        expect(delta).toBeLessThan(1);
      }
      for (const card of await area.locator(".task-card").all()) {
        const delta = await card.evaluate((c) => {
          const a = c.getBoundingClientRect(),
            b = c.querySelector(".time-dot")!.getBoundingClientRect();
          return Math.abs(a.top + a.height / 2 - b.top - b.height / 2);
        });
        expect(delta).toBeLessThan(1);
      }
      const dot = area.locator(".time-dot").first();
      await dot.hover();
      await expect(dot.getByRole("tooltip")).toContainText("开始");
    }
  });
for (const count of [1, 3])
  test("history timeline endpoints " + count, async ({ page }) => {
    const data = await (await page.request.get("/api/v1/overview")).json();
    data.devices.find((d: any) => d.id === "a1").state = "IDLE";
    await page.addInitScript(() =>
      Object.assign(window, { EventSource: class {} }),
    );
    await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
    await page.route("**/api/v1/print-history?*", async (r) => {
      const history = await (await r.fetch()).json();
      history.items = history.items.filter((i: any) => !i.open).slice(0, count);
      await r.fulfill({ json: history });
    });
    await page.goto("/#a1");
    const cards = page.locator(".chronology .task-card");
    await expect(cards).toHaveCount(count);
    await expect(
      page
        .locator(".chronology .period")
        .first()
        .evaluate((el) => getComputedStyle(el, "::before").content),
    ).resolves.toBe("none");
    for (const [card, edge] of [
      [cards.first(), "top"],
      [cards.last(), "bottom"],
    ] as const) {
      const diff = await card.evaluate(
        (c, side) =>
          Math.abs(
            parseFloat(getComputedStyle(c, "::before")[side]) -
              c.clientHeight / 2,
          ),
        edge,
      );
      expect(diff).toBeLessThan(1);
    }
  });

test("five history groups collapse hourly headings", async ({ page }) => {
  const data = await (await page.request.get("/api/v1/overview")).json();
  data.devices.find((d: any) => d.id === "a1").state = "IDLE";
  await page.addInitScript(() =>
    Object.assign(window, { EventSource: class {} }),
  );
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/api/v1/print-history?*", async (r) => {
    const history = await (await r.fetch()).json();
    const rows = history.items.filter((i: any) => !i.open);
    history.items = [0.5, 1, 6, 7, 8, 9, 12, 20, 24, 168].map((hours, i) => ({
      ...rows[i % rows.length],
      id: 100 - i,
      ended: data.timestamp - hours * 3600,
    }));
    await r.fulfill({ json: history });
  });
  await page.goto("/#a1");
  const area = page.locator(".chronology");
  await expect(area.locator(".past")).toHaveCount(10);
  for (const width of [1360, 390]) {
    await page.setViewportSize({ width, height: 1500 });
    const breaks = await area.evaluate((el) => {
      const segments = Array.from(el.querySelectorAll(".task-card,.period"))
        .slice(1)
        .map((row) => {
          const box = row.getBoundingClientRect(),
            line = getComputedStyle(row, "::before");
          return {
            start: box.top + parseFloat(line.top),
            end: box.bottom - parseFloat(line.bottom),
            content: line.content,
          };
        });
      return segments.filter(
        (line, i) =>
          line.content === "none" ||
          (i > 0 && !(Math.abs(line.start - segments[i - 1].end) < 1)),
      );
    });
    expect(breaks).toEqual([]);
    if (process.env.GROUP_CAPTURE)
      await area.screenshot({
        path:
          "artifacts/local-qa/continuous-axis/" +
          process.env.GROUP_CAPTURE +
          width +
          ".png",
      });
  }
  if (process.env.GROUP_CAPTURE !== "before") {
    await expect(area.locator(".period")).toHaveText([
      "最近 1 小时",
      "最近 12 小时",
      "最近 1 天",
      "最近 1 周",
      "更早",
    ]);
    expect(
      await area
        .locator(".past")
        .evaluateAll((cards) =>
          cards.map((c) =>
            c.previousElementSibling?.classList.contains("period"),
          ),
        ),
    ).toEqual([
      true,
      true,
      false,
      false,
      false,
      false,
      true,
      false,
      true,
      true,
    ]);
  }
});
