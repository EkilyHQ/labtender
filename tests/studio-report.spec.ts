import { expect, test, type Page } from "@playwright/test";

const stats = {
  finished: 12,
  cancelled: 2,
  failed: 1,
  pending: 0,
  duplicates: 5,
  unverified: 1,
  recorded: 15,
  elapsed: 11450,
  longest: 4021,
  parallel: 910,
  occupied: 10540,
  changes: 63,
  changeCoverage: 12,
  grams: {
    total: 1422.95,
    covered: 12,
    known: 12,
    flush: 18.2,
    tower: 15.1,
    other: 1389.65,
    unknown: 0,
  },
  seconds: {
    total: 12100,
    covered: 12,
    known: 12,
    flush: 600,
    tower: 20,
    other: 11480,
    unknown: 0,
  },
  palette: {
    count: 2,
    known: 12,
    top: [
      { rgb: "00B1B7", name: "松石绿", grams: 1000 },
      { rgb: "AABBCC", name: "#AABBCC", grams: 422.95 },
    ],
  },
};
const empty = {
  ...stats,
  finished: 0,
  cancelled: 0,
  failed: 0,
  elapsed: null,
  longest: null,
  parallel: null,
  recorded: 0,
  changes: null,
  duplicates: 0,
  palette: { count: 0, known: 0, top: [] },
};
function sample() {
  return {
    hosts: 2,
    offline: 0,
    unavailable: 0,
    incomplete: false,
    periods: {
      all: stats,
      month: { ...stats, finished: 8, changes: 27 },
      week: empty,
    },
  };
}
const reportUrl = "**/api/v1/studio-report?*";
const region = (p: Page) => p.getByRole("region", { name: "工作室战报" });
async function demo(page: Page) {
  const snapshot = await (await page.request.get("/api/v1/overview")).json();
  snapshot.timestamp = Date.parse("2026-12-01T00:01:00+08:00") / 1000;
  await page.addInitScript(() => {
    Object.defineProperty(window, "EventSource", {
      value: class {
        constructor() {
          Object.assign(window, { reportStream: this });
        }
      },
    });
  });
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: snapshot }));
  return snapshot;
}
test.use({ timezoneId: "Asia/Taipei" });

test("real demo history, aggregate only and no invented costs", async ({
  page,
  request,
}) => {
  const data = await (
    await request.get("/api/v1/studio-report?month=1&week=1")
  ).json();
  expect(data.periods.all.finished).toBe(3);
  expect(data.periods.all.failed).toBe(1);
  expect(data.periods.all.elapsed).toBe(14400);
  expect(data.periods.all.grams.total).toBeCloseTo(114.6);
  expect(data.periods.all.grams.flush).toBeNull();
  expect((await request.get("/api/v1/studio-report/source")).status()).toBe(
    403,
  );
  await page.goto("/");
  const card = region(page);
  await expect(card).toContainText("114.6 g");
  await expect(card).toContainText("暂无可拆分");
  await expect(card.locator(".reading").first()).toContainText("未知");
  await expect(card.locator(".insights")).toContainText("4 小时");
  const quick = card.locator(".quick");
  await expect(quick).not.toContainText("成功率");
  await expect(quick.locator(":scope > span")).toHaveCount(3);
  await expect(quick).toContainText("未计价");
  await expect(quick).not.toContainText("¥");
  await quick.click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(card.locator(".ratio")).toHaveCount(0);
  await card.getByRole("button", { name: "工作室战报" }).click();
  await expect(quick).toBeHidden();
  await expect(card.locator(".readings")).toBeHidden();
  await page.goto("/#a1");
  await expect(card).toHaveCount(0);
});

test("time windows, observed and projected times, drilldown and stable selection", async ({
  page,
}) => {
  const snapshot = await demo(page);
  const requests: string[] = [];
  await page.route(reportUrl, (r) => {
    requests.push(r.request().url());
    return r.fulfill({ json: sample() });
  });
  await page.goto("/");
  const card = region(page);
  await expect(
    card.getByRole("button", { name: "累计", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  await expect(card.locator(".reading").first()).toContainText("1.42 kg");
  await expect(card.locator(".reading").last()).toContainText("3 小时 21 分");
  await expect(card.locator(".insights")).toContainText("3 小时 10 分");
  await expect(card.locator(".meter .tower")).toHaveCount(2);
  const query = new URL(requests[0]).searchParams;
  expect(Number(query.get("month"))).toBe(
    Date.parse("2026-12-01T00:00:00+08:00") / 1000,
  );
  expect(Number(query.get("week"))).toBe(
    Date.parse("2026-11-25T00:00:00+08:00") / 1000,
  );
  await card.locator(".colors-preview").click();
  const dialog = page.getByRole("dialog", { name: "战报明细" });
  await expect(dialog).toContainText("松石绿");
  await expect(dialog).toContainText("#AABBCC");
  await expect(dialog).toContainText("合并 5 条重复上报");
  await expect(dialog).toContainText("可能包含重复记录");
  await expect(dialog).toContainText("1422.95 g");
  await expect(dialog.locator(".ratio b")).toHaveText("2.34 g");
  await dialog.locator("summary").click();
  await expect(dialog.getByText(/冲入模型/)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await card.getByRole("button", { name: "本月" }).click();
  await expect(card.locator(".insights")).toContainText("27 次");
  await card.getByRole("button", { name: "近 7 天" }).click();
  await expect(card).toContainText("没有已结束");
  expect(requests).toHaveLength(1);
  snapshot.timestamp += 86400;
  await page.evaluate(
    (s) => (window as any).reportStream.onmessage({ data: JSON.stringify(s) }),
    snapshot,
  );
  await expect.poll(() => requests.length).toBe(2);
  expect(Number(new URL(requests[1]).searchParams.get("week"))).toBe(
    Number(query.get("week")) + 86400,
  );
  await expect(card.getByRole("button", { name: "近 7 天" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

test("error, retry and incomplete data preserve ongoing jobs", async ({
  page,
}) => {
  const snapshot = await demo(page);
  let calls = 0;
  const some = sample();
  some.offline = 1;
  some.unavailable = 1;
  some.periods.all = {
    ...stats,
    pending: 3,
    grams: { ...stats.grams, covered: 5, unknown: 300, other: 1089.65 },
  };
  await page.route(reportUrl, async (r) => {
    calls++;
    if (calls === 2) return r.fulfill({ json: some });
    if (calls === 3)
      return r.fulfill({ json: { ...sample(), hosts: 0, incomplete: true } });
    return r.fulfill({ status: 503 });
  });
  await page.goto("/");
  const card = region(page);
  await expect(card).toContainText("正在分析 3 盘");
  expect(calls).toBe(2);
  await expect(card).not.toContainText(/暂时无法读取|重试/);
  await expect(page.locator(".printer-card").first()).toBeVisible();
  await expect(card).not.toContainText(/主机离线|未返回统计/);
  await expect(card).toContainText("正在分析 3 盘");
  await expect(card.locator(".meter .unknown")).toHaveCount(1);
  await card.getByRole("button", { name: "战报明细" }).click();
  await expect(page.getByRole("dialog")).toContainText("已拆分 5 盘");
  // The unclassified 300 g cannot dilute the estimate for these five plates.
  await expect(card.locator(".ratio b")).toHaveText("2.97 g");
  await page.getByRole("dialog").getByRole("button", { name: "关闭" }).click();
  snapshot.timestamp += 2;
  snapshot.devices[0].state = "FINISH";
  await page.evaluate(
    (s) => (window as any).reportStream.onmessage({ data: JSON.stringify(s) }),
    snapshot,
  );
  await expect.poll(() => calls).toBe(3);
  await expect(card).not.toContainText(/保留上次统计|连接失败/);
  await expect(card).toContainText("1.42 kg");
});

test("a missing first contribution is not zero, while verified empty and denied reports replace totals", async ({
  page,
}) => {
  const snapshot = await demo(page);
  snapshot.viewScope = "scope-a";
  const blank = { ...sample(), hosts: 1, periods: { all: empty, week: empty, month: empty } };
  const waiting = { ...blank, offline: 1, sync: { missingReports: 1 } };
  let payload: object = waiting;
  await page.route(reportUrl, (r) => r.fulfill({ json: payload }));
  await page.goto("/");
  const card = region(page);
  await expect(card).toContainText("打印记录尚未载入");
  await expect(card).not.toContainText(/还没有|完成 0 盘|同步|主机|重试/);
  async function update(next: object) {
    payload = next;
    snapshot.timestamp += 2;
    snapshot.devices[0].jobId = String(snapshot.timestamp);
    await page.evaluate(
      (s) => (window as any).reportStream.onmessage({ data: JSON.stringify(s) }),
      snapshot,
    );
  }
  await update(sample());
  await expect(card).toContainText("完成 12 盘");
  await update({ ...waiting, hosts: 2 });
  await expect(card).toContainText("更新于");
  await expect(card).toContainText("完成 12 盘");
  await card.getByRole("button", { name: "近 7 天" }).click();
  await expect(card).toContainText("打印记录尚未载入");
  await expect(card).not.toContainText(/完成 0 盘|还没有/);
  await card.getByRole("button", { name: "累计" }).click();
  await expect(card).toContainText("完成 12 盘");
  await update(waiting);
  await expect(card).toContainText("更新于");
  await expect(card).toContainText("完成 12 盘");
  await update(blank);
  await expect(card).toContainText("完成 0 盘");
  await expect(card).toContainText("还没有");
  await update({ ...sample(), sync: { missingReports: 1 } });
  await expect(card).toContainText("按已获取的记录统计");
  await expect(card).toContainText("完成 12 盘");
  await update(waiting);
  await expect(card).toContainText("更新于");
  await expect(card).toContainText("完成 12 盘");
  await update(sample());
  await expect(card).not.toContainText("按已获取的记录统计");
  await update({ ...waiting, sync: { denied: true, missingReports: 1 } });
  await expect(card).toContainText("打印记录尚未载入");
  await expect(card).not.toContainText("完成 12 盘");
});

test("compact light and dark layouts at desktop and mobile widths", async ({
  page,
}) => {
  await demo(page);
  const data = sample();
  data.periods.all = {
    ...stats,
    elapsed: 400000000,
    changes: 143215,
    parallel: 123456780,
    grams: {
      ...stats.grams,
      total: 1234567.95,
      flush: 70204.77,
      tower: 14200.7,
      other: 1150162.48,
    },
    seconds: {
      ...stats.seconds,
      total: 412345678,
      flush: 2142345,
      tower: 54882,
      other: 410148451,
    },
  };
  await page.route(reportUrl, (r) => r.fulfill({ json: data }));
  await page.goto("/");
  for (const width of [320, 375, 390, 600, 768, 960, 1024, 1237, 1440]) {
    await page.setViewportSize({ width, height: 780 });
    await page.emulateMedia({ colorScheme: width % 2 ? "light" : "dark" });
    const card = region(page);
    await expect(card.locator(".readings")).toBeVisible();
    const overflow = await card.evaluate((el) =>
      [
        el,
        ...el.querySelectorAll(
          ".reading,.readings,.head,.insights,.split-legend,.main-number",
        ),
      ]
        .filter((x) => x.scrollWidth > x.clientWidth + 1)
        .map((x) => x.className),
    );
    expect(overflow, String(width)).toEqual([]);
    await card.getByRole("button", { name: "战报明细" }).click();
    const modal = page.getByRole("dialog");
    await expect(modal).toBeVisible();
    expect(
      await modal.evaluate(
        (el) =>
          el.scrollWidth <= el.clientWidth &&
          el.getBoundingClientRect().bottom <= innerHeight,
      ),
      String(width),
    ).toBe(true);
    await page.keyboard.press("Escape");
  }
});

test("report details keep production alongside the summary on wide screens", async ({
  page,
}) => {
  await page.goto("/");
  await region(page).getByRole("button", { name: "战报明细" }).click();
  const dialog = page.getByRole("dialog", { name: "战报明细" });
  await expect(dialog.getByText("生产节奏")).toBeVisible();
  for (const width of [1440, 960, 959, 390, 320]) {
    await page.setViewportSize({ width, height: 720 });
    const layout = await dialog.evaluate((el) => {
      const rect = (selector: string) =>
        el.querySelector(selector)!.getBoundingClientRect();
      const summary = rect(".summary-block"),
        production = rect(".production"),
        materials = rect(".materials");
      const body = el.querySelector(".body")!;
      return {
        wide:
          production.left >= summary.right &&
          production.top === summary.top &&
          materials.left === summary.left,
        stacked:
          production.top >= summary.bottom &&
          materials.top >= production.bottom,
        overflow: body.scrollWidth - body.clientWidth,
      };
    });
    expect(layout, String(width)).toEqual({
      wide: width >= 960,
      stacked: width < 960,
      overflow: 0,
    });
  }
  await dialog.locator(".source").scrollIntoViewIfNeeded();
  await expect(dialog.getByRole("button", { name: "关闭" })).toBeInViewport();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});
