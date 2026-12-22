import { test, expect, type Page } from "@playwright/test";
// A refresh can still be fetching when the last UI assertion completes.
// Finish intercepted requests before Playwright disposes their responses.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const filename = "A1-Circuit04-7be84115.gcode.3mf";
const trays = [
  {
    id: 0,
    label: "AMS Lite 1 · 1",
    color: "FFFFFF",
    colorName: "玉石白",
    profile: "GFA00",
  },
  {
    id: 1,
    label: "AMS Lite 1 · 2",
    color: "3F8E43",
    colorName: "圣诞绿",
    profile: "GFA00",
  },
  {
    id: 2,
    label: "AMS Lite 1 · 3",
    color: "000000",
    colorName: "黑色",
    profile: "GFA00",
  },
  {
    id: 3,
    label: "AMS Lite 1 · 4",
    color: "FF9016",
    colorName: "南瓜橙",
    profile: "GFA00",
  },
];
const plan = {
  printer: "Bambu Lab A1",
  filename,
  bed: "纹理 PEI 打印板",
  nozzles: [0.4],
  plate: 1,
  cover: true,
  grams: 58.65,
  seconds: 4980,
  storage: "ftps",
  token: "mock-ticket",
  reasons: [],
  filaments: [
    {
      index: 0,
      type: "PLA",
      tool: 0,
      color: "000000",
      colorName: "黑色",
      profile: "GFA00",
      grams: 31.15,
      choices: trays,
      suggested: 2,
    },
    {
      index: 1,
      type: "PLA",
      tool: 0,
      color: "FF9016",
      colorName: "南瓜橙",
      profile: "GFA00",
      grams: 14.5,
      choices: trays,
      suggested: 3,
    },
    {
      index: 2,
      type: "PLA",
      tool: 0,
      color: "FFFFFF",
      colorName: "玉石白",
      profile: "GFA00",
      grams: 13,
      choices: trays,
      suggested: 0,
    },
  ],
};
async function fixture(page: Page, manage = true, demo = false) {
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
    data.demo = demo;
    Object.assign(data.devices[0], {
      canReprint: true,
      state: "FINISH",
      jobId: undefined,
      progress: 100,
      materials: trays.map((t) => ({
        ...t,
        status: "loaded",
        type: "PLA",
        active: false,
      })),
    });
    await page.evaluate((data) => {
      Object.assign(window, { testData: data });
    }, data);
    await r.fulfill({ json: data });
  });
  await page.route("**/api/v1/access", (r) => r.fulfill({ json: { manage } }));
  await page.route("**/api/v1/devices/*/live", (r) => r.abort());
  await page.route("**/print-history?*", async (route) => {
    const data = await (await route.fetch()).json();
    data.items = data.items.filter((x: { open: boolean }) => !x.open);
    Object.assign(data.items[0], {
      id: 49,
      task: "A1-Circuit04-7be84115",
      archived: true,
      state: "FINISH",
      first: 1797090458,
      ended: 1797095541,
      progress: 100,
      layer: 17,
      layers: 17,
      slice: { filename, plate: 1, grams: 58.65 },
    });
    await route.fulfill({ json: data });
  });
  await page.route("**/print-history/*/archive**", async (route) => {
    const part = route.request().url().split("/archive")[1];
    const resp = await route.fetch({
      url: new URL("/api/v1/devices/a1/job/sample" + part, page.url()).href,
    });
    if (!part)
      return route.fulfill({
        json: {
          ...(await resp.json()),
          filename,
          plate: 1,
          grams: plan.grams,
          seconds: plan.seconds,
          filaments: plan.filaments.map((row) => ({
            ...row,
            color: "#" + row.color,
          })),
        },
      });
    await route.fulfill({ response: resp });
  });
  await page.goto("/#a1");
  await page.locator(".history-line").first().waitFor();
}
async function viewArchive(page: Page, manage = true, demo = false) {
  await fixture(page, manage, demo);
  const first = page.locator(".past").first();
  await first.locator(".history-line").click();
  await expect(first.locator("canvas.geometry[data-ready=true]")).toBeVisible();
  return first.getByRole("button", { name: "重新打印" });
}

async function onsiteCheck(page: Page) {
  await page.route("**/manage/reprint/bed", (r) => {
    expect(r.request().postDataJSON()).toEqual({ token: plan.token });
    return r.fulfill({
      json: { check: "bed-1", expiresIn: 89, saving: false, capturedAt: null },
    });
  });
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "核对打印板" }).click();
  await expect(dialog).toContainText("未取得新画面");
  await expect(dialog.getByRole("checkbox")).not.toBeChecked();
  await expect(dialog.getByRole("button", { name: "开始打印" })).toBeDisabled();
}

test("archived plate, matching color, explicit confirmation and exactly one start", async ({
  page,
}) => {
  const calls: unknown[] = [];
  await page.route("**/manage/reprint/*", async (r) => {
    calls.push(r.request().postDataJSON());
    expect(r.request().headers()["x-labtender"]).toBe("manage");
    if (r.request().url().endsWith("prepare")) return r.fulfill({ json: plan });
    return r.fulfill({ status: 202, json: { status: "accepted" } });
  });
  const open = await viewArchive(page);
  await expect(open).toBeVisible();
  expect(calls).toHaveLength(0);
  await open.click();
  const modal = page.getByRole("dialog");
  await expect(modal).toContainText("纹理 PEI 打印板");
  expect(calls).toEqual([{ device: "a1", record: 49 }]);
  const start = modal.getByRole("button", { name: "开始打印" });
  await expect(start).toHaveCount(0);
  await expect(modal.getByRole("combobox").nth(2)).toHaveValue("0");
  await onsiteCheck(page);
  const check = modal.getByRole("checkbox");
  await check.check();
  await expect(start).toBeEnabled();
  await modal.getByRole("button", { name: "上一步" }).click();
  await modal.getByRole("combobox").first().selectOption("1");
  await expect(start).toHaveCount(0);
  await expect(modal).toContainText("已选耗材与原切片不同");
  await onsiteCheck(page);
  await check.check();
  await start.evaluate((el) => {
    (el as HTMLButtonElement).click();
    (el as HTMLButtonElement).click();
  });
  await expect(modal).toContainText("打印机已接收请求");
  expect(calls).toEqual([
    { device: "a1", record: 49 },
    {
      token: plan.token,
      slots: [1, 3, 0],
      confirmed: true,
      cleared: true,
      check: "bed-1",
    },
  ]);
  await modal.getByText("知道了").click();
  await expect(modal).toHaveCount(0);
  await expect(page.locator(".history-line").first()).toBeVisible();
});
test("small screen: busy and nozzle blockers, manual remap, stale submission, uncertain reply", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 580 });
  await page.emulateMedia({ colorScheme: "dark" });
  let checks = 0,
    sends = 0;
  const different = {
    ...plan,
    filaments: [
      {
        ...plan.filaments[0],
        color: "00B1B7",
        colorName: "松石绿",
        suggested: null,
      },
    ],
  };
  await page.route("**/manage/reprint/*", async (r) => {
    if (r.request().url().endsWith("prepare"))
      return r.fulfill({
        json:
          ++checks === 1
            ? { ...plan, token: null, reasons: ["正在执行任务", "喷嘴不匹配"] }
            : different,
      });
    return ++sends === 1
      ? r.fulfill({ status: 409, json: { detail: "设备状态或耗材已变化" } })
      : r.abort();
  });
  const open = await viewArchive(page);
  await open.click();
  const modal = page.getByRole("dialog");
  await expect(modal).toContainText("喷嘴不匹配");
  await expect(modal.getByRole("button", { name: "开始打印" })).toHaveCount(0);
  for (let i = 0; i < 2; i++) {
    await modal.getByText("重新检查").click();
    await expect(modal).toContainText("缺少原色");
    expect(
      await modal.evaluate((el) => el.scrollWidth - el.clientWidth),
    ).toBeLessThanOrEqual(1);
    await expect(
      modal.getByRole("button", { name: "核对打印板" }),
    ).toBeDisabled();
    await modal.getByRole("combobox").selectOption("1");
    await onsiteCheck(page);
    await modal.getByRole("checkbox").check();
    await modal.getByRole("button", { name: "开始打印" }).click();
    if (!i) await expect(modal).toContainText("设备状态或耗材已变化");
  }
  await expect(modal).toContainText("尚未确认是否开印");
  await expect(modal.getByRole("button", { name: "开始打印" })).toHaveCount(0);
  expect(sends).toBe(2);
});
for (const outcome of ["lost", "gateway"]) {
  test("a missing start receipt is never replayed: " + outcome, async ({page}) => {
    let sends = 0;
    let release!: () => void;
    const hold = new Promise<void>((resolve) => { release = resolve; });
    await page.route("**/manage/reprint/prepare", r => r.fulfill({json:plan}));
    await page.route("**/manage/reprint/start", async r => {
      sends++;
      if (outcome === "lost") await hold;
      await r.fulfill({status:502,json:{detail:"proxy 502 private-host"}}).catch(()=>{});
    });
    const open = await viewArchive(page);
    await open.click();
    const modal = page.getByRole("dialog");
    await onsiteCheck(page);
    await modal.getByRole("checkbox").check();
    await modal.getByRole("button",{ name:"开始打印" }).click();
    await expect.poll(()=>sends).toBe(1);
    try {
      if(outcome === "lost"){
        await page.evaluate(()=>{
          const {testData,testEvents} = window as any;
          const printer=testData.devices[0];
          printer.canReprint=false;
          printer.online=false;
          printer.meshOnline=false;
          printer.state="OFFLINE";
          testData.timestamp++;
          testEvents.onmessage({data:JSON.stringify(testData)});
        });
        await expect(modal).toHaveCount(0);
        await expect(page.getByRole("alert").filter({hasText:"尚未确认是否开印"})).toBeVisible();
        await page.evaluate(()=>{
          const {testData,testEvents} = window as any;
          const printer=testData.devices[0];
          printer.canReprint=true;
          printer.online=true;
          printer.meshOnline=true;
          printer.state="IDLE";
          testData.timestamp++;
          testEvents.onmessage({data:JSON.stringify(testData)});
        });
        await page.getByRole("button",{name:"已核对",exact:true}).click();
        await expect(modal).toHaveCount(0);
      } else {
        await expect(modal).toContainText("尚未确认是否开印");
        await expect(modal).not.toContainText(/proxy 502|private-host/);
      }
      await expect(page.getByRole("button",{name:"开始打印"})).toHaveCount(0);
      expect(sends).toBe(1);
    } finally {release();}
  });
}

test("live changes invalidate the confirmation and Escape stays on the same print", async ({
  page,
}) => {
  await page.route("**/manage/reprint/prepare", (r) =>
    r.fulfill({ json: plan }),
  );
  const open = await viewArchive(page);
  await open.click();
  const modal = page.getByRole("dialog");
  await onsiteCheck(page);
  await modal.getByRole("checkbox").check();
  await page.evaluate(() => {
    const { testData, testEvents } = window as any;
    testData.devices[0].materials[1].color = "101010";
    testData.timestamp++;
    testEvents.onmessage({ data: JSON.stringify(testData) });
  });
  await expect(modal).toContainText("耗材已变化");
  await page.keyboard.press("Escape");
  await expect(modal).toHaveCount(0);
  await expect(page).toHaveURL(/#a1$/);
  await expect(page.locator(".history-line").first()).toBeVisible();
});
for (const mode of ["demo", "read-only"])
  test(
    mode + " dashboard keeps downloads but has no reprint action",
    async ({ page }) => {
      const open = await viewArchive(page, mode === "demo", mode === "demo");
      await expect(open).toHaveCount(0);
      await expect(
        page.getByRole("link", { name: "下载原文件" }),
      ).toBeVisible();
    },
  );

test("busy reprint can queue, move, drag and remove without a print command", async ({
  page,
}) => {
  const item = { record: 32, id: 1, task: "原有任务", plate: 1, seconds: 3600 };
  const second = {
    record: 49,
    id: 2,
    task: "A1-Circuit04-7be84115",
    plate: 1,
    seconds: 4980,
  };
  const calls: any[] = [];
  let starts = 0;
  let queue = { revision: 1, items: [item] };
  await page.route("**/manage/reprint/*", async (r) => {
    const op = r.request().url().split("/").at(-1);
    if (op === "prepare")
      return r.fulfill({
        json: {
          ...plan,
          token: null,
          canQueue: true,
          reasons: ["打印机正在执行任务"],
        },
      });
    if (op !== "queue") {
      starts++;
      return r.abort();
    }
    const body = r.request().postDataJSON();
    calls.push(body);
    expect(r.request().headers()["x-labtender"]).toBe("manage");
    expect(body.revision).toBe(queue.revision);
    const items = queue.items.slice();
    if (body.record) items.push(second);
    else {
      const at = items.findIndex((x) => x.id === body.entry);
      const [moved] = items.splice(at, 1);
      if (body.position != null) items.splice(body.position, 0, moved);
    }
    queue = { revision: queue.revision + 1, items };
    await r.fulfill({ json: queue });
  });
  const open = await viewArchive(page);
  await page.evaluate((printQueue) => {
    const { testData, testEvents } = window as any;
    Object.assign(testData.devices[0], {
      printQueue,
      state: "RUNNING",
      task: "当前任务",
      minutes: 25,
    });
    testData.timestamp++;
    testEvents.onmessage({ data: JSON.stringify(testData) });
  }, queue);
  await open.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: "开始打印" })).toHaveCount(0);
  await dialog.getByText("加入队列", { exact: true }).click();
  await expect(dialog).toHaveCount(0);
  const list = page.locator(".queue-list");
  const rows = list.locator("li");
  await expect(rows).toHaveCount(2);
  await expect(rows.last()).toContainText(second.task);
  expect(calls).toEqual([{ device: "a1", record: 49, revision: 1 }]);
  expect((await list.boundingBox())!.y).toBeLessThan(
    (await page.locator(".task-line").boundingBox())!.y,
  );
  await page.evaluate(() => {
    const { testData, testEvents } = window as any;
    testData.timestamp++;
    testEvents.onmessage({ data: JSON.stringify(testData) });
  });
  await expect(rows).toHaveCount(2);
  await list.getByLabel("上移第 2 项").click();
  await expect(rows.first()).toContainText(second.task);
  await rows.first().locator(".grip").dragTo(rows.last());
  await expect(rows.first()).toContainText(item.task);
  await page.setViewportSize({ width: 320, height: 680 });
  await list.getByLabel("移除第 1 项").click();
  await expect(list.getByText("确认移除")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
  await list.getByText("确认移除").click();
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText(second.task);
  expect(starts).toBe(0);
  expect(calls).toHaveLength(4);
});

test("idle queue starts only through a fresh head-bound confirmation", async ({
  page,
}) => {
  const first = {
    record: 49,
    id: 5,
    task: "A1-Circuit04-7be84115",
    plate: 1,
    seconds: 4980,
  };
  let starts = 0;
  await fixture(page);
  await page.evaluate(
    (printQueue) => {
      const { testData, testEvents } = window as any;
      Object.assign(testData.devices[0], { printQueue });
      testData.timestamp++;
      testEvents.onmessage({ data: JSON.stringify(testData) });
    },
    { revision: 5, items: [first] },
  );
  await page.route("**/manage/reprint/*", async (r) => {
    const body = r.request().postDataJSON();
    if (r.request().url().endsWith("prepare")) {
      expect(body).toEqual({ device: "a1", record: 49, entry: 5 });
      return r.fulfill({ json: { ...plan, canQueue: false } });
    }
    expect(r.request().url()).toMatch(/\/start$/);
    starts++;
    return r.fulfill({
      status: 202,
      json: { status: "accepted", queue: { revision: 7, items: [] } },
    });
  });
  await page.getByText("核对首项").click();
  const dialog = page.getByRole("dialog");
  await onsiteCheck(page);
  await expect(dialog.getByRole("checkbox")).toBeVisible();
  await expect(dialog.getByText("加入队列")).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "开始打印" })).toBeDisabled();
  expect(starts).toBe(0);
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: "开始打印" }).click();
  await expect(dialog).toContainText("打印机已接收请求");
  await expect(page.locator(".queue-list")).toHaveCount(0);
  await dialog.getByText("知道了").click();
  await expect(page.locator(".history-line").first()).toBeVisible();
  expect(starts).toBe(1);
});

test("another window changing the head invalidates the open confirmation", async ({
  page,
}) => {
  const item = { record: 49, id: 1, task: "同一盘", plate: 1, seconds: 1609 };
  await fixture(page);
  async function update(id: number) {
    await page.evaluate(
      (first) => {
        const { testData, testEvents } = window as any;
        testData.devices[0].printQueue = { revision: first.id, items: [first] };
        testData.timestamp++;
        testEvents.onmessage({ data: JSON.stringify(testData) });
      },
      { ...item, id },
    );
  }
  let sends = 0;
  await page.route("**/manage/reprint/*", (r) => {
    if (r.request().url().endsWith("prepare"))
      return r.fulfill({ json: { ...plan, canQueue: false } });
    sends++;
    return r.abort();
  });
  await update(1);
  await page.getByText("核对首项").click();
  const modal = page.getByRole("dialog");
  await onsiteCheck(page);
  await modal.getByRole("checkbox").check();
  await expect(modal.getByRole("button", { name: "开始打印" })).toBeEnabled();
  await update(2);
  await expect(modal).toContainText("队首任务已变化");
  await expect(modal.getByRole("button", { name: "开始打印" })).toHaveCount(0);
  expect(sends).toBe(0);
});

test("queued reprints show the selected plate's settings, independent of live readings", async ({
  page,
}) => {
  await fixture(page, false);
  const slice = {
    model: "Bambu Lab A1",
    bed: "纹理 PEI 打印板",
    nozzles: [{ number: 1, material: "不锈钢", diameter: 0.2 }],
    layers: 96,
    layerHeight: 0.1,
    walls: 4,
    filaments: [
      {
        id: 1,
        type: "PLA",
        color: "00AE42",
        colorName: "拓竹绿",
        materialName: "PLA Basic",
        nozzle: 1,
        nozzleTemperature: 220,
        firstNozzleTemperature: 220,
        bedTemperature: 65,
        firstBedTemperature: 65,
      },
    ],
  };
  await page.route("**/print-history/49/archive", (r) =>
    r.fulfill({
      json: { filename, plate: 1, size: 100, slice },
    }),
  );
  await page.evaluate(() => {
    const { testData, testEvents } = window as any;
    testData.devices[0].printQueue = {
      revision: 1,
      items: [{ id: 1, record: 49, task: "队列切片", plate: 1, seconds: 3412 }],
    };
    testData.timestamp++;
    testEvents.onmessage({ data: JSON.stringify(testData) });
  });
  await page.locator(".queue-item").click();
  const dialog = page.getByRole("dialog");
  const facts = dialog.locator(".facts");
  await expect(facts).toContainText("0.2 mm · 不锈钢");
  await expect(facts).toContainText("纹理 PEI 打印板");
  await expect(facts).toContainText("220°C");
  await expect(facts).toContainText("65°C");
  await expect(dialog.getByText("拓竹绿")).not.toBeVisible();
  await dialog.getByText("切片明细", { exact: false }).first().click();
  await expect(dialog.getByText("拓竹绿")).toBeInViewport();
  await expect(dialog.getByText("墙层数")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "开始打印" })).toHaveCount(0);
});

test("queue details follow the chosen entry even if another client reorders or removes it", async ({
  page,
}) => {
  const posts: string[] = [];
  page.on("request", (req) => {
    if (req.method() === "POST") posts.push(req.url());
  });
  await fixture(page, false);
  const archive = {
    id: 1,
    record: 49,
    task: "归档样例",
    plate: 1,
    seconds: 4980,
  };
  const upload = {
    id: 2,
    record: null,
    task: "上传样例",
    plate: 2,
    seconds: 300,
  };
  async function update(
    revision: number,
    items: Array<typeof archive | typeof upload>,
  ) {
    await page.evaluate(
      (printQueue) => {
        const { testData, testEvents } = window as any;
        Object.assign(testData.devices[0], {
          printQueue,
          state: "RUNNING",
          task: "打印中样例",
        });
        testData.timestamp++;
        testEvents.onmessage({ data: JSON.stringify(testData) });
      },
      { revision, items },
    );
  }
  const previews: string[] = [];
  page.on("request", (r) => {
    if (r.url().endsWith("/paths")) previews.push(r.url());
  });
  let reads = 0;
  await page.route("**/devices/a1/queue/2**", async (r) => {
    const part = r.request().url().split("/queue/2")[1];
    if (!part && ++reads === 1) return r.fulfill({ status: 503 });
    const response = await r.fetch({
      url: new URL("/api/v1/devices/a1/job/sample" + part, page.url()).href,
    });
    if (!part)
      return r.fulfill({
        json: {
          ...(await response.json()),
          plate: 2,
          slice: {
            nozzles: [
              { diameter: 0.4, material: "硬化钢" },
              { diameter: 0.6, material: "硬化钢" },
            ],
            filaments: [
              {
                id: 1,
                type: "PLA",
                nozzle: 1,
                nozzleTemperature: 220,
                bedTemperature: 55,
                firstBedTemperature: 60,
              },
              {
                id: 2,
                type: "PLA-S",
                nozzle: 2,
                nozzleTemperature: 210,
                bedTemperature: 55,
                firstBedTemperature: 60,
              },
            ],
          },
        },
      });
    return r.fulfill({ response });
  });
  await update(2, [archive, upload]);
  const rows = page.locator(".queue-item");
  const dialog = page.getByRole("dialog");
  await expect(rows).toHaveCount(2);
  expect(reads).toBe(0);
  await rows.first().focus();
  await page.keyboard.press("Enter");
  await expect(dialog).toHaveAccessibleName(/排队任务详情.*归档样例/);
  await expect(dialog).toContainText("历史重打");
  await expect(dialog.locator(".settings")).toHaveCount(0);
  await expect(
    dialog.locator("canvas.geometry[data-ready=true]"),
  ).toBeVisible();
  expect(previews.at(-1)).toMatch(/print-history\/49\/archive\/paths$/);
  await expect(dialog.getByRole("button", { name: "开始打印" })).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(rows.first()).toBeFocused();
  await page.setViewportSize({ width: 320, height: 600 });
  await rows.last().click();
  await expect(dialog).toContainText("排队切片暂不可用");
  await dialog.getByText("重试").click();
  await expect(dialog).toContainText("本地上传");
  await expect(dialog).toContainText("第 2 盘");
  await expect(dialog.locator(".facts")).toContainText("0.4 / 0.6 mm · 硬化钢");
  await expect(dialog.locator(".facts")).toContainText("见耗材明细");
  await expect(dialog.locator(".facts")).toContainText("首层 60°C，其余 55°C");
  await expect(dialog.locator(".facts")).toContainText("未记录");
  expect(
    await dialog
      .locator(".body")
      .evaluate((el) => el.scrollWidth <= el.clientWidth),
  ).toBe(true);
  await expect(
    dialog.locator("canvas.geometry[data-ready=true]"),
  ).toBeVisible();
  expect(previews.at(-1)).toMatch(/devices\/a1\/queue\/2\/paths$/);
  await expect(dialog.locator("a[download]")).toHaveCount(0);
  await expect(dialog.getByLabel("预览层")).toHaveValue("200");
  await update(3, [upload, archive]);
  await expect(dialog).toHaveAccessibleName(/排队任务详情.*上传样例/);
  await expect(dialog).toContainText("第 1 / 2 项");
  await expect(dialog.getByLabel("预览层")).toHaveValue("200");
  expect(reads).toBe(2);
  await update(4, [archive]);
  await expect(dialog).toHaveCount(0);
  await expect(rows).toHaveCount(1);
  expect(posts).toEqual([]);
});

const photo =
  "data:image/svg+xml," +
  encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 450"><rect width="800" height="450" fill="gray"/></svg>',
  );

test("bed capture is explicit, retakes invalidate old clearance and labels cannot start a print", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 590 });
  await page.emulateMedia({ colorScheme: "dark" });
  let count = 0;
  const labels: unknown[] = [],
    starts: unknown[] = [];
  await page.route("**/manage/reprint/prepare", (r) =>
    r.fulfill({ json: { ...plan, saveBedPhotos: true } }),
  );
  await page.route("**/manage/reprint/bed", (r) => {
    expect(r.request().postDataJSON()).toEqual({ token: plan.token });
    return r.fulfill({
      json: {
        check: "sample-" + ++count,
        image: photo,
        capturedAt: 1797145500,
        expiresIn: 89,
        saving: true,
      },
    });
  });
  await page.route("**/manage/reprint/bed/label", (r) => {
    const body = r.request().postDataJSON();
    labels.push(body);
    return r.fulfill({
      json:
        body.label === "occupied"
          ? { sampleSaved: true }
          : {
              sampleSaved: true,
              check: "onsite",
              saving: false,
              expiresIn: 72,
            },
    });
  });
  await page.route("**/manage/reprint/start", (r) => {
    starts.push(r.request().postDataJSON());
    return r.fulfill({
      status: 202,
      json: { status: "accepted", sampleSaved: true },
    });
  });
  await (await viewArchive(page)).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("照片将加入工作室数据集");
  expect(count).toBe(0);
  await dialog.getByRole("button", { name: "核对打印板" }).click();
  const start = dialog.getByRole("button", { name: "开始打印" });
  const clear = dialog.getByRole("button", { name: "安全" });
  await expect(start).toBeDisabled();
  await expect(dialog.getByAltText("本次核对的打印板画面")).toBeVisible();
  await dialog.getByRole("button", { name: "放大打印板照片" }).click();
  const viewer = page.getByRole("dialog", { name: "打印板照片" });
  await viewer.getByRole("button", { name: "放大" }).click();
  await page.keyboard.press("Escape");
  await expect(viewer).not.toBeVisible();
  expect(count).toBe(1);
  await expect(start).toBeDisabled();
  await clear.click();
  await expect(start).toBeEnabled();
  await dialog.getByRole("button", { name: "重新拍摄" }).click();
  await expect(clear).toHaveAttribute("aria-pressed", "false");
  await expect(start).toBeDisabled();
  await dialog.getByRole("button", { name: "危险" }).click();
  await expect(dialog).toContainText("请清理后重新拍摄");
  expect(
    await dialog
      .locator(".review .warning")
      .evaluate((el) => el.scrollWidth - el.clientWidth),
  ).toBeLessThanOrEqual(1);
  await expect(start).toBeDisabled();
  await expect(clear).toHaveCount(0);
  await expect(dialog.getByRole("checkbox")).toHaveCount(0);
  await dialog.getByRole("button", { name: "重新拍摄" }).click();
  await dialog.getByRole("button", { name: "看不清" }).click();
  await expect(start).toBeDisabled();
  await expect(dialog.getByRole("checkbox")).not.toBeChecked();
  await expect(dialog.getByRole("img")).toHaveCount(0);
  await dialog.getByRole("checkbox").check();
  await expect(start).toBeEnabled();
  await dialog.getByRole("button", { name: "重新拍摄" }).click();
  await expect(start).toBeDisabled();
  expect(starts).toEqual([]);
  expect(labels).toEqual([
    { token: plan.token, check: "sample-2", label: "occupied" },
    { token: plan.token, check: "sample-3", label: "uncertain" },
  ]);
  await clear.click();
  expect(
    await dialog
      .locator(".review")
      .evaluate((el) => el.scrollWidth - el.clientWidth),
  ).toBeLessThanOrEqual(1);
  await start.click();
  await expect(dialog).toContainText("清床照片已标注");
  expect(starts).toEqual([
    {
      token: plan.token,
      check: "sample-4",
      cleared: true,
      confirmed: true,
      slots: [2, 3, 0],
    },
  ]);
});

test("bed review expires, rechecks on network errors and never starts on dismiss", async ({
  page,
}) => {
  let requests = 0;
  await page.route("**/manage/reprint/prepare", (r) =>
    r.fulfill({ json: plan }),
  );
  await page.route("**/manage/reprint/bed", (r) =>
    ++requests === 1
      ? r.abort()
      : r.fulfill({
          json: {
            check: "temporary",
            image: photo,
            capturedAt: 1797145500,
            expiresIn: 1,
            saving: false,
          },
        }),
  );
  await (await viewArchive(page)).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "核对打印板" }).click();
  await expect(dialog).toContainText("核对失败");
  await expect(dialog.getByRole("button", { name: "开始打印" })).toBeDisabled();
  await dialog.getByRole("button", { name: "重新拍摄" }).click();
  await expect(dialog).toContainText("仅供本次核对");
  await dialog.getByRole("button", { name: "安全" }).click();
  await expect(dialog).toContainText("核对已过期");
  await expect(dialog.getByRole("button", { name: "开始打印" })).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  expect(requests).toBe(2);
});

test("bed photo consent follows the saved printer, capture and review respect the studio policy", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const devices = [
    {
      id: "a1",
      name: "Test A1",
      templateId: "bambu-a1",
      serial: "SERIAL001",
      enabled: true,
      online: true,
      host: "192.168.1.10",
      saveBedPhotos: false,
    },
    {
      id: "x2d",
      name: "Test X2D",
      templateId: "bambu-x2d",
      serial: "SERIAL002",
      enabled: true,
      online: true,
      host: "192.168.1.11",
      saveBedPhotos: true,
    },
    {
      id: "photo",
      name: "Photo",
      templateId: "princiao-smart-2-pro",
      enabled: true,
      online: true,
      host: "192.168.1.12",
    },
  ];
  await page.route("**/manage/devices", async (r) => {
    const data = await (await r.fetch()).json();
    await r.fulfill({ json: { ...data, devices, demo: false } });
  });
  await page.route("**/manage/save", (r) => {
    const request = r.request().postDataJSON();
    expect(request.id).toBe("x2d");
    expect(request.saveBedPhotos).toBe(false);
    devices[1].saveBedPhotos = false;
    return r.fulfill({ json: { id: "x2d", ok: true } });
  });
  const items = [
    {
      id: "c".repeat(32),
      source: "mcp",
      label: "pending",
      origin: "upload",
      plate: 1,
      captured: 1797145500,
      bed: "PEI",
    },
  ];
  await page.route("**/manage/bed/*", (r) => {
    const request = r.request().postDataJSON();
    expect(request.device).toBe("x2d");
    expect(r.request().headers()["x-labtender"]).toBe("manage");
    if (r.request().url().endsWith("photo"))
      return r.fulfill({ json: { image: photo } });
    if (r.request().url().endsWith("capture")) {
      items.unshift({
        ...items[0],
        origin: "manual",
        source: "web",
        plate: 0,
        id: "m".repeat(32),
      });
    }
    if (request.label === "delete")
      items.splice(
        items.findIndex((item) => item.id === request.id),
        1,
      );
    else if (request.label) items[0].label = request.label;
    return r.fulfill({ json: { items, limit: 500 } });
  });
  await page.goto("/#settings");
  const choice = page.locator(".choice");
  await choice.filter({hasText:"Test A1"}).click();
  const toggle = page.getByRole("switch", { name: "保存清床照片" });
  await expect(toggle).toHaveAttribute("aria-checked", "false");
  const back = page
    .locator("dialog.option-sheet[open] .bar")
    .getByRole("button", { name: "关闭", exact: true });
  await back.click();
  await choice.filter({hasText:"Photo"}).click();
  await expect(toggle).toHaveCount(0);
  await back.click();
  await choice.filter({hasText:"Test X2D"}).click();
  await expect(toggle).toHaveAttribute("aria-checked", "true");
  await page.getByRole("button", { name: "查看标注" }).click();
  const samples = page.getByRole("dialog", { name: "清床标注" });
  await samples.getByRole("button", { name: "拍照并加入工作室数据集" }).click();
  await expect(samples).toContainText("手动采集");
  await expect(samples).toContainText("待标注 2");
  await expect(samples.getByText("拍照保存")).toBeVisible();
  await page.setViewportSize({ width: 320, height: 590 });
  expect(
    await samples.evaluate((e) => e.scrollWidth - e.clientWidth),
  ).toBeLessThanOrEqual(1);
  await page.setViewportSize({ width: 390, height: 844 });
  page.once("dialog", (d) => d.accept());
  await samples.getByRole("button", { name: "删除照片" }).click();
  await expect(samples).toContainText("待标注 1");
  await samples.getByRole("button", { name: "关闭" }).click();
  await toggle.click();
  await expect(page.getByText("保存配置后生效")).toBeVisible();
  await page.getByRole("button", { name: "保存配置" }).click();
  await expect(page.getByText("已保存", { exact: true })).toBeVisible();
  await expect(toggle).toHaveAttribute("aria-checked", "false");
  await page.getByRole("button", { name: "查看标注" }).click();
  const dialog = page.getByRole("dialog", { name: "清床标注" });
  await expect(dialog.getByAltText("本机保存的打印板照片")).toBeVisible();
  await expect(
    dialog.getByRole("button", { name: "拍照并加入工作室数据集" }),
  ).toHaveCount(0);
  await expect(dialog).toContainText("待标注 1");
  await dialog.getByRole("button", { name: "危险" }).click();
  await expect(dialog).toContainText("待标注 0");
  await expect(dialog.getByRole("button", { name: "危险" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await dialog.getByRole("button", { name: "看不清" }).click();
  await expect(dialog.getByRole("button", { name: "看不清" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  page.once("dialog", (d) => d.dismiss());
  await dialog.getByRole("button", { name: "删除照片" }).click();
  expect(items).toHaveLength(1);
  page.once("dialog", (d) => d.accept());
  await dialog.getByRole("button", { name: "删除照片" }).click();
  await expect(dialog).toContainText("还没有清床照片");
  expect(items).toHaveLength(0);
  expect(devices[0].saveBedPhotos).toBe(false);
});

for (const width of [390, 1280])
  test("long archived reprint name " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const name =
      "X2D_Improved_Hook_Slot_-_Easy_Removal_(Cable_Mod_Fit)_" +
      "Handle_".repeat(20) +
      " (2).gcode.3mf";
    await page.route("**/manage/reprint/prepare", (r) =>
      r.fulfill({
        json: {
          ...plan,
          filename: name,
          storage: "internal",
          printer: "Bambu Lab X2D",
        },
      }),
    );
    await (await viewArchive(page)).click();
    const modal = page.locator("dialog:has(#print-again)");
    const title = modal.locator(".file-info strong");
    await expect(title).toBeVisible();
    if (process.env.SHOT)
      await modal.screenshot({
        path:
          "artifacts/local-qa/reprint-name/" +
          process.env.SHOT +
          width +
          ".png",
      });
    await expect(title).toHaveAttribute("title", name);
    expect(
      await title.evaluate(
        (el) =>
          el.scrollWidth <= el.clientWidth &&
          el.scrollHeight <= el.clientHeight,
      ),
    ).toBeTruthy();
    expect(
      await title.evaluate(
        (el) =>
          el.getBoundingClientRect().right <=
          el.closest("dialog")!.getBoundingClientRect().right,
      ),
    ).toBeTruthy();
    expect(
      await modal.evaluate((el) => el.scrollWidth <= el.clientWidth),
    ).toBeTruthy();
  });

test("archived task splits on desktop and stacks on mobile", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  const action = await viewArchive(page);
  const dialog = page.getByRole("dialog");
  const layout = () =>
    dialog.evaluate((el) => {
      const preview = el.querySelector(".stage")!.getBoundingClientRect();
      const info = el.querySelector(".details")!.getBoundingClientRect();
      const body = el.querySelector(".body")!;
      return [
        preview.right <= info.left,
        preview.top >= info.bottom,
        body.scrollWidth <= body.clientWidth,
      ];
    });
  expect(await layout()).toEqual([true, false, true]);
  await dialog.getByLabel("全屏预览").click();
  await expect(action).toBeHidden();
  await dialog.getByLabel("退出模型全屏").click();
  await expect(action).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await layout()).toEqual([false, true, true]);
});
