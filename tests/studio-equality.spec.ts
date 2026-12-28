import { test, expect, type Page } from "@playwright/test";
import { studioFixture, mac, pi, pc } from "./studio-fixture";

const group = "e9".repeat(32);
const version = "06".repeat(32);
const physical = "c8".repeat(32);
const second = "aa".repeat(32);
const fixture = [
  { node: mac, name: "Mac", fingerprint: "1189A0291F35C72893BC" },
  { node: pi, name: "树莓派 3", fingerprint: "47C01FFD6B29E17D244A" },
  { node: pc, name: "树莓派 5", fingerprint: "107B82CFE24CDB46E832" },
];
const prior = process.env.STUDIO_BASELINE;
const capture = process.env.STUDIO_GALLERY;
const now = 1782037200;
const items = ["相机热靴保护盖", "线轴支架", "线轴支架"].map((task, i) => ({
  id: i + 13,
  taskId: String(i + 3).repeat(64),
  task,
  seconds: [3360, 8220, 8220][i],
  plate: i ? 2 : 1,
  record: null,
  sha256: i ? group : physical,
}));
function state() {
  const parameters = {
    model: "A1",
    format: "3mf",
    plate: "1",
    diameter: "0.4",
    bed: "textured",
  };
  return {
    enabled: true,
    revision: 28,
    jobs: [
      {
        id: "a".repeat(64),
        status: "finished",
        name: "收纳盒",
        physical,
        changed: now - 310,
        record: 2 ** 48 + 10,
        plate: 2,
      },
      {
        id: "b".repeat(64),
        status: "cancelled",
        name: "接口保护套",
        physical: second,
        changed: now - 3200,
        plate: 1,
      },
    ],
    devices: [
      {
        physical,
        name: "Bambu Lab A1",
        kind: "3d",
        rotation: false,
        migrated: true,
        pending: "",
        revision: 4,
        items: [...items],
      },
      {
        physical: second,
        name: "Bambu Lab X2D",
        kind: "3d",
        rotation: false,
        migrated: false,
        pending: "",
        revision: 0,
        items: [] as typeof items,
      },
    ],
    compute: [
      {
        id: "1".repeat(32),
        name: "双面名牌.3mf",
        status: "saved",
        kind: "draft",
        parameters,
        attachments: 1,
        input: group,
        version: "2.6.0",
      },
      {
        id: "2".repeat(32),
        name: "标签底座.3mf",
        kind: "slice",
        status: "running",
        progress: 62,
        parameters,
        attachments: 0,
        version: "2.6.0",
      },
      {
        id: "3".repeat(32),
        name: "抽屉分隔板.3mf",
        kind: "slice",
        status: "done",
        parameters,
        attachments: 0,
        version: "2.6.0",
      },
    ],
    readOnly: false,
    localWrites: false,
    scope: group,
    changed: now - 20,
    blocked: false,
    error: 0,
    posts: [] as Record<string, unknown>[],
    receipts: [] as string[],
    loseReply: false,
  };
}

test.beforeEach(async ({ page }) => {
  if (prior) {
    await page.route("**/*", async (r) => {
      const p = new URL(r.request().url()).pathname;
      if (p === "/" || (p.startsWith("/assets/") && !p.includes("..")))
        return r.fulfill({ path: prior + (p === "/" ? "/index.html" : p) });
      return r.fallback();
    });
  }
  await page.emulateMedia({ reducedMotion: "reduce", colorScheme: "light" });
  await page.clock.setFixedTime(new Date(now * 1000));
});
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});
async function shot(page: Page, name: string) {
  if (!capture) return;
  await page.mouse.move(2, 2);
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({
    path: capture + "/" + name + ".png",
    animations: "disabled",
  });
}
async function tasks(
  page: Page,
  s: ReturnType<typeof state>,
  stale = false,
  mobile = false,
) {
  await page.addInitScript(() => {
    Object.assign(window, {
      EventSource: class extends EventTarget {
        close() {}
      },
    });
  });
  const data = await (await page.request.get("/api/v1/overview")).json();
  const [a, b] = data.devices;
  Object.assign(data, {
    demo: false,
    timestamp: now,
    studioTasks: true,
    viewScope: group,
    viewPending: [],
    devices: [a, b],
  });
  Object.assign(a, {
    name: "Bambu Lab A1",
    state: "IDLE",
    updated: now,
    progress: null,
    minutes: null,
    online: true,
    errors: [],
    studioPhysical: physical,
    studioPlan: true,
    studioPending: s.devices[0].pending,
    printQueue: { revision: 4, items },
  });
  Object.assign(b, {
    name: "Bambu Lab X2D",
    state: "RUNNING",
    updated: now,
    progress: 62,
    minutes: 78,
    online: true,
    errors: [],
    studioPhysical: second,
  });
  if (stale) Object.assign(b, { updated: now - 93, meshQuality: { age: 93 } });
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: true } }),
  );
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/manage/studio/operations/**", (r) => {
    s.receipts.push(r.request().url());
    return r.fulfill({ json: { queue: s.devices[0] } });
  });
  await page.route(/\/manage\/studio\/tasks(?:\?|$)/, (r) => {
    if (s.error) return r.fulfill({ status: s.error });
    if (r.request().method() === "GET") {
      const q = new URL(r.request().url()).searchParams;
      const window = Number(q.get("window")) || 40;
      const work = s.compute.filter(
        (t) => q.get("background") === "1" || t.kind !== "analysis",
      );
      return r.fulfill({
        json: {
          ...s,
          compute: work.slice(0, window),
          workCount: work.length,
          backgroundCount:
            s.compute.length -
            s.compute.filter((t) => t.kind !== "analysis").length,
        },
      });
    }
    const input = r.request().postDataJSON();
    expect(r.request().headers()["x-labtender"]).toBe("manage");
    s.posts.push(input);
    if (input.action === "preview" || input.action === "preview-all") {
      const review = {
          physical: second,
          snapshot: version,
          sources: fixture.slice(1).map((f, i) => ({
            ...f,
            revision: 5,
            pending: [],
            missing: s.blocked && i === 1 ? [{ name: "支架" }] : [],
            items: items
              .filter((_, j) => (i ? j === 2 : j < 2))
              .map((t) => ({ ...t, file: { sha: t.sha256 } })),
          })),
      };
      if (input.action === "preview") return r.fulfill({ json: review });
      return r.fulfill({
        json: {
          plans: [
            { ...review, kind: "3d", name: s.devices[1].name },
            { physical: group, name: "Princiao Smart 2 Pro", kind: "photo",
              snapshot: physical, sources: fixture.map(f => ({
                ...f, revision: 0, pending: [], missing: [], items: [],
              })) },
          ],
        },
      });
    }
    if (input.action === "migrate-all")
      for (const device of s.devices) device.migrated = true;
    if (input.action === "removed" || input.action === "position") {
      const plan = s.devices[0];
      const [one] = plan.items.splice(
        plan.items.findIndex((t) => t.id === input.entry),
        1,
      );
      if (input.action === "position")
        plan.items.splice(input.position, 0, one);
      plan.revision++;
    }
    if (input.action === "migrate") s.devices[1].migrated = true;
    s.revision++;
    if (s.loseReply) return r.abort();
    return r.fulfill({ json: { ok: true } });
  });
  await page.route("**/manage/studio/drafts/**/start", (r) => {
    s.posts.push(r.request().postDataJSON());
    s.compute[0].status = "waiting";
    s.revision++;
    return r.fulfill({ json: { ok: true } });
  });
  await page.goto("/");
  const nav = page.locator("#navigation");
  if (mobile) await page.getByRole("button", { name: "设备导航" }).click();
  await expect(
    nav.getByText("Bambu Lab X2D", { exact: true }).first(),
  ).toBeVisible();
  if (!prior || s.localWrites) {
    await nav.getByRole("button", { name: "任务中心" }).click();
    if (!s.error)
      await expect(page.locator(".task-center .plan").first()).toBeVisible();
  }
  return page.locator(".task-center");
}

test("queue operations bind the exact item and resolve a lost response by GET only", async ({
  page,
}) => {
  test.skip(!!prior);
  const s = state();
  const panel = await tasks(page, s);
  await expect(panel.locator(".job")).toHaveCount(3);
  await expect(panel.locator(".job").nth(2)).toContainText("线轴支架");
  s.loseReply = true;
  await panel.getByRole("button", { name: "移除 线轴支架" }).last().click();
  await panel.getByText("确认移除").click();
  await expect(panel.locator(".job")).toHaveCount(2);
  expect(s.posts).toEqual([
    {
      action: "removed",
      entry: 15,
      taskId: items[2].taskId,
      physical,
      revision: 4,
      op: expect.stringMatching(/^[0-9a-f]{32}$/),
    },
  ]);
  expect(s.receipts).toHaveLength(1);
  expect(s.receipts[0]).toContain(
    "/" + s.posts[0].op + "?physical=" + physical,
  );
  await panel.getByRole("button", { name: "上移 线轴支架" }).click();
  await expect(panel.locator(".job").first()).toContainText("线轴支架");
  expect(s.posts).toHaveLength(2);
  await expect(panel.getByRole("alert")).toHaveCount(0);
});
for (const mobile of [false, true]) {
  test(
    "one task center and explicit migration order " +
      (mobile ? "mobile" : "desktop"),
    async ({ page }) => {
      const screen = mobile ? "phone" : "queue";
      await page.setViewportSize(
        mobile ? { width: 390, height: 844 } : { width: 1360, height: 880 },
      );
      const s = state();
      const panel = await tasks(page, s, false, mobile);
      await shot(page, screen);
      if (prior) {
        for (const name of ["review", "drafts", "records"])
          await shot(page, screen + "-" + name);
        return;
      }
      await expect(panel).not.toContainText(/中转|网络|主机|同步|开印/);
      expect(
        await panel
          .locator(".plan header")
          .evaluateAll((rows) =>
            rows.every((row) =>
              Array.from(row.children).every(
                (child) =>
                  child.getBoundingClientRect().bottom <
                  row.getBoundingClientRect().bottom - 5,
              ),
            ),
          ),
      ).toBeTruthy();
      const fits = () =>
        page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
      expect(await fits()).toBeTruthy();
      await panel.getByText("计算与草稿").click();
      await expect(panel.getByText("标签底座.3mf")).toBeVisible();
      await panel.getByText("参数和原件").first().click();
      await expect(panel.getByText("附件 1")).toBeVisible();
      await shot(page, screen + "-drafts");
      expect(await fits()).toBeTruthy();
      await panel.getByText("继续切片").click();
      await expect(panel.getByText(/等待计算/)).toBeVisible();
      expect(s.posts).toEqual([{ input: group, version: "2.6.0" }]);
      await panel.getByText("任务记录").click();
      await expect(panel.getByText(/设备报告完成/)).toBeVisible();
      await shot(page, screen + "-records");
      expect(await fits()).toBeTruthy();
      await panel.getByText("打印队列").click();
      await panel.getByText("核对队列").click();
      const review = page.getByRole("dialog");
      await expect(review.getByText("核对原队列")).toBeVisible();
      const submit = review.getByText("切换到工作室队列");
      await expect(submit).toBeDisabled();
      await expect(
        review.getByRole("button", { name: "延后" }).first(),
      ).toBeDisabled();
      await review.getByRole("button", { name: "提前" }).last().click();
      await shot(page, screen + "-review");
      expect(
        await review.evaluate((d) => d.scrollWidth <= d.clientWidth),
      ).toBeTruthy();
      await review.getByRole("checkbox").check();
      await submit.click();
      await expect(review).toHaveCount(0);
      expect(s.posts[2]).toEqual({
        action: "migrate",
        physical: second,
        snapshot: version,
        confirmed: true,
        order: [items[0].taskId, items[2].taskId, items[1].taskId],
      });
    },
  );
}

test("uncertain attempts stay locked, stale progress cannot count as a live status", async ({
  page,
}) => {
  const s = state();
  s.devices[0].pending = "uncertain";
  s.blocked = true;
  const panel = await tasks(page, s, true);
  if (!prior) {
    await expect(panel.getByText(/发送结果待核对/)).toBeVisible();
    await expect(page.locator("#navigation")).toContainText("发送待核对");
    await expect(panel.locator(".plan").last()).toContainText("更新于");
    await expect(panel.locator(".plan").last()).not.toContainText("打印中");
    await expect(
      panel.getByRole("button", { name: "下移 线轴支架" }).first(),
    ).toBeDisabled();
    await expect(
      panel.getByRole("button", { name: "移除 相机热靴保护盖" }),
    ).toBeDisabled();
  }
  await shot(page, "uncertain");
  if (!prior) {
    await panel.getByText("核对队列").click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("1 项缺少原件");
    await expect(dialog.getByRole("checkbox")).toHaveCount(0);
    await expect(dialog.getByText("切换到工作室队列")).toBeDisabled();
    expect(s.posts.map((p) => p.action)).toEqual(["preview"]);
  }
  await shot(page, "locked");
});

for (const mobile of [false, true]) {
  const screen = mobile ? "phone" : "desktop";
  test("studio autonomy • all plans " + screen, async ({ page }) => {
    await page.setViewportSize(
      mobile ? { width: 390, height: 844 } : { width: 1360, height: 900 },
    );
    const s = state();
    s.localWrites = true;
    s.devices.push({
      ...s.devices[1],
      physical: group,
      name: "Princiao Smart 2 Pro",
      kind: "photo",
    });
    const panel = await tasks(page, s, false, mobile);
    await expect(panel.locator(".plan")).toHaveCount(3);
    await shot(page, screen + "-plans");
    if (prior) await panel.getByText("核对队列").click();
    else await panel.getByText("核对全部").click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByRole("checkbox")).toBeVisible();
    await shot(page, screen + "-review");
    expect(await dialog.evaluate(d => d.scrollWidth <= d.clientWidth)).toBeTruthy();
    if (prior) return;
    await expect(dialog).toContainText("Princiao Smart 2 Pro");
    const confirm = dialog.getByText("确认统一队列");
    await expect(confirm).toBeDisabled();
    await expect(dialog.getByRole("button", {name:"延后"}).first()).toBeDisabled();
    await dialog.getByRole("button", {name:"提前"}).last().click();
    await dialog.getByRole("checkbox").check();
    await confirm.click();
    await expect(dialog).toHaveCount(0);
    expect(s.posts).toEqual([
      { action: "preview-all" },
      {
        action: "migrate-all",
        confirmed: true,
        plans: [
          { physical: second, snapshot: version, order: [items[0].taskId, items[2].taskId, items[1].taskId] },
          { physical: group, snapshot: physical, order: [] },
        ],
      },
    ]);
    await expect(panel.getByText("核对全部")).toHaveCount(0);
  });
}

test("studio autonomy • missing original blocks the whole cutover", async ({page}) => {
  const s = state();
  s.localWrites = true;
  s.blocked = true;
  s.devices.push({...s.devices[1], physical:group, kind:"photo", name:"Princiao Smart 2 Pro"});
  const panel = await tasks(page, s);
  if (prior) await panel.getByText("核对队列").click();
  else await panel.getByText("核对全部").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("1 项缺少原件");
  await shot(page, "missing");
  if (prior) return;
  await expect(dialog.getByRole("checkbox")).toHaveCount(0);
  await expect(dialog.getByText("确认统一队列")).toBeDisabled();
  expect(s.posts).toEqual([{action:"preview-all"}]);
});

test("studio autonomy • minority can resume drafts but cannot change queues", async ({page}) => {
  const s = state();
  s.readOnly = true;
  s.localWrites = true;
  const panel = await tasks(page, s);
  await expect(panel.getByRole("button",{name:"移除 相机热靴保护盖"})).toBeDisabled();
  await panel.getByText("计算与草稿").click();
  await expect(panel.getByText("标签底座.3mf")).toBeVisible();
  await shot(page,"draft");
  if (prior) return;
  await expect(panel).not.toContainText(/只读|投票|网络/);
  await expect(panel.getByText("取消计算")).toBeEnabled();
  await panel.getByText("继续切片").click();
  await expect(panel.getByText(/等待计算/)).toBeVisible();
  expect(s.posts).toEqual([{input:group,version:"2.6.0"}]);
  s.error = 503;
  await expect(panel.getByText("取消计算").first()).toBeDisabled({timeout:8000});
});

test("studio autonomy • one roster, independent delivery grant", async ({page}) => {
  await page.setViewportSize({width: 1360, height: 900});
  const { map } = await studioFixture(page, {automatic:true});
  const posts: object[] = [];
  const members = [...fixture, {name: "Ubuntu", node: "d".repeat(32), fingerprint: "37737AC86F10C757CF79"}]
    .map((m, i) => ({...m, domain:["家","工作室","工作室","办公室"][i], revision:116,
      voter:i!==2, authorized:true, caughtUp:i!==2, key:String(i).repeat(64), online:true,
      priority:!i?80:null, reachable:!i, failures:0, voterReady:true}));
  const placement = {automatic:true, distinct:3, correlated:[pi,pc], pending:false};
  await page.route("**/manage/studio/**", r => {
    if (r.request().method()==="POST") {
      const body = r.request().postDataJSON();
      posts.push(body);
      placement.automatic = !!body.automatic;
      return r.fulfill({json:{ok:true}});
    }
    return r.fulfill({json: r.request().url().endsWith("/health") ? {
      enabled:true, ready:true, local:mac, localWrites:true, version, epoch:3, revision:116,
      domainRevision:1, majority:2, members, placement, profiles:[], unresolved:0,
      replicas:{listed:42,present:42,checked:42,complete:116,recovered:42,protected:42,verifiedAt:now-90,verifiedRevision:116},
    } : []});
  });
  await page.route("**/manage/resident", r => r.fulfill({json:{
    members, version, enabled:true, studioVoters:true, owner:members[0].key,
    ballots:2, term:54, quorum:2, votes:2, voters:3, canChange:!!prior, phase:"running", routes:{}, uncertain:[],
  }}));
  await map.getByRole("button",{name:/运行状况/}).click();
  const area = page.locator(".protection").first();
  await expect(area).toContainText("Ubuntu");
  await area.evaluate(e=>e.scrollIntoView({block:"start"}));
  await shot(page,"placement");
  if (!prior) {
    await expect(area).toContainText("按故障域自动选择投票成员");
    await expect(area).toContainText("等待同步");
    await area.getByText("更改投票成员").click();
    await area.getByText("确认更改投票成员").click();
    await area.getByText("恢复自动选择").click();
    await area.getByText("确认恢复自动选择").click();
    await expect(area).toContainText("按故障域自动选择投票成员");
    expect(posts).toHaveLength(2);
    expect(posts[1]).toEqual({epoch:3, version, automatic:true});
  }
  await page.getByText("常驻服务",{exact:true}).click();
  const service = page.locator(".resident");
  await expect(service).toContainText("运行中 · Mac");
  await service.evaluate(e=>e.scrollIntoView({block:"start"}));
  await shot(page,"linked");
  if (!prior) {
    await expect(service).toContainText("投票成员跟随工作室");
    await expect(service.getByText("调整投票成员")).toHaveCount(0);
  }
});

test("a minority can browse tasks but cannot change a queue, resume or cancel work", async ({
  page,
}) => {
  test.skip(!!prior);
  const s = state();
  s.readOnly = true;
  const panel = await tasks(page, s);
  await expect(panel.getByText(/只读/)).toBeVisible();
  await expect(panel.locator(".job")).toHaveCount(3);
  await expect(
    panel.getByRole("button", { name: "移除 相机热靴保护盖" }),
  ).toBeDisabled();
  await panel.getByText("计算与草稿").click();
  await expect(panel.getByText("继续切片")).toBeDisabled();
  await expect(panel.getByText("取消计算")).toBeDisabled();
  await expect(panel.getByText("下载产物")).toBeVisible();
  s.readOnly = false;
  await expect(panel.getByText("继续切片")).toBeEnabled({ timeout: 8000 });
  expect(s.posts).toHaveLength(0);
});

test("portable training and background calculations keep internal inputs private", async ({
  page,
}) => {
  test.skip(!!prior);
  const s = state();
  s.compute.push({
    ...s.compute[2],
    kind: "train",
    name: "清床训练",
    id: "b".repeat(32),
    status: "failed",
  });
  s.compute.push({
    ...s.compute[2],
    kind: "analysis",
    name: "耗材分析任务",
    id: "c".repeat(32),
  });
  for (let i = 0; i < 40; i++)
    s.compute.push({
      ...s.compute[2],
      id: (i + 100).toString(16).padStart(32, "0"),
      name: "已完成模型" + i,
    });
  const panel = await tasks(page, s);
  await panel.getByText("计算与草稿").click();
  const training = panel.locator(".line").filter({ hasText: "清床训练" });
  await expect(training).toContainText("失败");
  await expect(training.locator("a")).toHaveCount(0);
  await expect(panel.getByText("耗材分析任务")).toHaveCount(0);
  await expect(panel.getByText("已完成模型39")).toHaveCount(0);
  await panel.getByText("加载更多计算任务").click();
  await expect(panel.getByText("已完成模型39")).toBeVisible();
  await panel.getByRole("button", { name: /显示耗材分析/ }).click();
  const analysis = panel.locator(".line").filter({ hasText: "耗材分析任务" });
  await expect(analysis).toContainText("计算完成");
  await expect(analysis.locator("a")).toHaveCount(0);
  await panel.getByRole("button", { name: /隐藏耗材分析/ }).click();
  await expect(analysis).toHaveCount(0);
});

test("changing studio closes an edit even when the new revision is lower", async ({
  page,
}) => {
  test.skip(!!prior);
  const s = state();
  const panel = await tasks(page, s);
  await panel.getByRole("button", { name: "移除 相机热靴保护盖" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  s.devices = [];
  s.jobs = [];
  s.compute = [];
  s.scope = "d".repeat(64);
  s.revision = 1;
  await expect(panel.getByText("还没有可用的打印机")).toBeVisible({
    timeout: 8000,
  });
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(panel).not.toContainText("相机热靴保护盖");
  expect(s.posts).toHaveLength(0);
});

test("partial HTTP loss freezes edits, denied access discards the plan and its open dialog", async ({
  page,
}) => {
  test.skip(!!prior);
  const s = state();
  const panel = await tasks(page, s);
  await panel.getByRole("button", { name: "移除 相机热靴保护盖" }).click();
  s.error = 502;
  const modal = page.getByRole("dialog");
  await expect(modal.getByText("确认移除")).toBeDisabled({ timeout: 8000 });
  await expect(panel.locator(".job")).toHaveCount(3);
  await expect(panel).toContainText("只读");
  s.error = 403;
  await expect(panel).toContainText("访问权限已失效", { timeout: 8000 });
  await expect(modal).toHaveCount(0);
  await expect(panel).not.toContainText("相机热靴保护盖");
  expect(s.posts).toHaveLength(0);
});

test("empty studio offers one settings entry and no actions", async ({
  page,
}) => {
  test.skip(!!prior);
  const s = state();
  s.devices = [];
  s.compute = [];
  s.jobs = [];
  // Begin on a populated plan so the empty transition exercises polling.
  const seed = state();
  const panel = await tasks(page, seed);
  Object.assign(seed, s, { revision: 29 });
  await expect(panel.getByText("还没有可用的打印机")).toBeVisible({
    timeout: 8000,
  });
  await expect(panel.locator(".job")).toHaveCount(0);
  await panel.getByText("计算与草稿").click();
  await expect(panel.getByText("暂无计算任务或草稿")).toBeVisible();
  await panel.getByText("任务记录").click();
  await expect(panel.getByText("暂无任务记录")).toBeVisible();
});
test("device consent binds the current roster and is never checked implicitly", async ({
  page,
}) => {
  const { map } = await studioFixture(page, { automatic: true });
  const requests: object[] = [];
  await page.route("**/manage/mesh", (r) =>
    r.fulfill({
      json: {
        key: "3".repeat(64),
        ready: true,
        enabled: true,
        name: "Mac",
        lan: true,
        lanEnabled: true,
        peers: [],
        workspace: {
          group,
          version,
          local: fixture[0],
          members: fixture,
          sharing: { enabled: false, ready: false, rotation: 0 },
        },
      },
    }),
  );
  await page.route("**/manage/workspace", (r) => {
    requests.push(r.request().postDataJSON());
    return r.fulfill({ json: { ok: true } });
  });
  await map.locator(".tail-status").click();
  const section = page.locator(".mesh").first();
  await expect(section.getByText("工作室成员", { exact: true })).toBeVisible();
  await section
    .getByText("工作室成员", { exact: true })
    .evaluate((e) => e.scrollIntoView({ block: "center" }));
  await shot(page, "members");
  if (!prior) {
    await section.getByText("核对并开启").click();
    const modal = section.locator("dialog[open]");
    await expect(modal).toContainText(/成员能解密设备访问码/);
    await expect(modal).toContainText("本机指纹");
    const submit = modal.getByText("确认开启共享");
    await expect(submit).toBeDisabled();
    await shot(page, "consent");
    await modal.getByRole("checkbox").check();
    await submit.click();
    await expect.poll(() => requests.length).toBe(1);
    expect(requests[0]).toEqual({
      action: "share",
      group,
      version,
      fingerprint: fixture[0].fingerprint,
      share: "devices-tasks-and-studio-data/v1",
    });
  } else await shot(page, "consent");
});

test("only diagnostics shows copy verification, voting and rotation", async ({
  page,
}) => {
  const { map } = await studioFixture(page, { automatic: true });
  const posts: string[] = [];
  const json = {
    enabled: true,
    ready: true,
    version,
    epoch: 3,
    revision: 116,
    domainRevision: 1,
    majority: 2,
    continuity: { stage: "two-voters", voterLossBudget: 0 },
    local: mac,
    unresolved: 0,
    members: fixture.map((v, i) => ({
      ...v,
      domain: i ? "工作室" : "家",
      voter: i < 2,
      authorized: true,
      revision: 116,
    })),
    profiles: [{ name: "Bambu Lab A1", physical, revision: 3, rotation: true }],
    replicas: {
      listed: 42,
      present: 42,
      checked: 42,
      recovered: 42,
      protected: 41,
      complete: 116,
      verifiedAt: now - 90,
      verifiedRevision: 116,
    },
  };
  await page.route("**/manage/studio/**", (r) => {
    const key = r.request().url().split("/").at(-1)!;
    if (r.request().method() === "POST") posts.push(key);
    return r.fulfill({
      json:
        key === "health"
          ? json
          : key === "replicas"
            ? [
                {
                  type: "file",
                  label: "标签底座.3mf",
                  digest: physical,
                  complete: true,
                  available: true,
                  recovered: true,
                  protected: false,
                  domains: 1,
                  copies: 2,
                },
              ]
            : { ok: true },
    });
  });
  await map.getByRole("button", { name: /运行状况/ }).click();
  const health = page.getByRole("region", { name: "工作室运行状况" });
  await expect(health).toBeVisible();
  if (!prior) {
    const protection = health.locator(".protection");
    await expect(protection).toContainText("独立读取通过");
    await expect(protection).toContainText("目前需要两台投票主机同时在线");
    await expect(protection).toContainText("在这里核验新码");
    await expect(protection).toContainText("41");
    await protection.evaluate((e) => e.scrollIntoView({ block: "start" }));
    await shot(page, "health");
    await protection.getByText("独立核验本机").click();
    await expect.poll(() => posts).toEqual(["audit"]);
    await protection.getByRole("button", { name: "核验新码", exact: true }).click();
    await expect(protection.locator("#studio-new-code")).toHaveAttribute(
      "type",
      "password",
    );
    await protection.getByText("取消", { exact: true }).click();
    await protection.getByText("划分故障域").click();
    await expect(
      protection.getByRole("textbox", { name: /的故障域$/ }),
    ).toHaveCount(3);
    expect(posts).toEqual(["audit"]);
  } else {
    await health.evaluate((e) => e.scrollIntoView({ block: "start" }));
    await shot(page, "health");
  }
});

for (const width of [1440, 390]) {
  test(
    "service handover is a separate explicit joint majority decision " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      const { map } = await studioFixture(page, { automatic: true });
      const posts: object[] = [];
      const members = ["Mac", "Ubuntu", "树莓派 3", "树莓派 5"].map(
        (name, i) => ({
          name,
          key: String(i).repeat(64),
          priority: i === 0 ? 80 : null,
          voter: i < 3,
          voterReady: i !== 2,
          online: i !== 2,
          reachable: i === 0,
          failures: 0,
        }),
      );
      await page.route("**/manage/resident", async (r) => {
        if (r.request().method() === "POST") {
          posts.push(r.request().postDataJSON());
          return r.fulfill({ json: { ok: true } });
        }
        return r.fulfill({
          json: {
            members,
            version,
            enabled: true,
            owner: members[0].key,
            ballots: 2,
            term: 54,
            quorum: 2,
            votes: 2,
            voters: 3,
            canChange: !posts.length,
            changing: !!posts.length,
            phase: posts.length ? "changing" : "running",
            routes: {},
            uncertain: [],
          },
        });
      });
      await map.getByRole("button", { name: /运行状况/ }).click();
      await page.getByText("常驻服务", { exact: true }).click();
      const panel = page.locator(".resident");
      await expect(panel).toContainText("运行中 · Mac");
      const name = width === 390 ? "service-mobile" : "service";
      if (prior) {
        await shot(page, name);
        return;
      }
      await panel.getByText("调整投票成员", { exact: true }).click();
      const controls = panel
        .locator("details")
        .filter({ hasText: "核对新名单" });
      const submit = controls.getByRole("button", { name: "核对新名单" });
      await expect(submit).toBeDisabled();
      await controls.getByLabel(/树莓派 3/).uncheck();
      await expect(submit).toBeDisabled();
      await controls.getByLabel(/树莓派 5/).check();
      await expect(submit).toBeEnabled();
      await submit.scrollIntoViewIfNeeded();
      expect(
        await panel.evaluate((e) => e.scrollWidth - e.clientWidth),
      ).toBeLessThan(2);
      await shot(page, name);
      page.once("dialog", (d) => d.dismiss());
      await submit.click();
      expect(posts).toEqual([]);
      page.once("dialog", async (d) => {
        expect(d.message()).toContain("Mac、Ubuntu、树莓派 5");
        expect(d.message()).toContain("暂停收发");
        await d.accept();
      });
      await submit.click();
      await expect(panel).toContainText("正在等待旧票");
      await expect(submit).toHaveCount(0);
      expect(posts).toEqual([
        {
          action: "voters",
          version,
          confirm: true,
          voters: [members[0].key, members[1].key, members[3].key],
        },
      ]);
    },
  );

  test(
    "recover a draft receipt without reuploading or starting a slice " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      const { createHash } = await import("node:crypto");
      const bytes = Buffer.from("solid demo\nendsolid demo");
      const sha = createHash("sha256").update(bytes).digest("hex");
      await page.addInitScript(() =>
        Object.assign(window, {
          EventSource: class extends EventTarget {
            close() {}
          },
        }),
      );
      await page.route("**/api/v1/access", (r) =>
        r.fulfill({ json: { manage: true } }),
      );
      await page.route("**/api/v1/devices/*/live", (r) => r.abort());
      await page.route("**/api/v1/overview", async (r) => {
        const data = await (await r.fetch()).json();
        const a = data.devices.find((d: { id: string }) => d.id === "a1");
        Object.assign(a, {
          canReprint: true,
          online: true,
          state: "FINISH",
          printQueue: { revision: 4, items: [] },
          name: "A1",
          studioPhysical: physical,
          studioPlan: true,
        });
        return r.fulfill({
          json: { ...data, studioTasks: true, demo: false, devices: [a] },
        });
      });
      await page.route("**/manage/slicing", (r) =>
        r.fulfill({
          json: [
            {
              id: "bambu-studio",
              provider: "bambu-studio",
              name: "设计工作站",
              node: pc,
              transport: "lan",
              engine: "Bambu Studio",
              version: "1.0.0",
              capability: "slice",
              busy: false,
              presets: [
                { model: "A1", diameter: "0.4", quality: "0.20mm Standard" },
              ],
              compute: {
                version: 1,
                cores: 10,
                cpu: 7,
                memory: 8192,
                free: 3072,
              },
            },
          ],
        }),
      );
      const calls: string[] = [];
      let id = "";
      await page.route("**/manage/studio/drafts/**", async (r) => {
        const req = r.request();
        id = new URL(req.url()).pathname.split("/").pop()!;
        calls.push(req.method() + " " + id);
        expect(req.postDataBuffer()).toEqual(bytes);
        expect(decodeURIComponent(req.headers()["x-labtender-filename"])).toBe(
          "线轴.stl",
        );
        return r.fulfill({ status: 502, body: "not for display" });
      });
      await page.route("**/manage/compute/jobs/**", (r) => {
        const req = r.request();
        calls.push(
          req.method() + " " + new URL(req.url()).pathname.split("/").pop(),
        );
        return r.fulfill({
          json: { id, phase: "saved", studio: true, inputSha256: sha },
        });
      });
      await page.goto("/#a1");
      await page.getByRole("button", { name: "新建任务" }).click();
      await page.getByLabel("选择 3MF 文件").setInputFiles({
        name: "线轴.stl",
        mimeType: "model/stl",
        buffer: bytes,
      });
      await expect(
        page.getByRole("button", { name: "开始切片" }),
      ).toBeEnabled();
      const save = page.getByRole("button", { name: "保存草稿" });
      if (!prior) await save.scrollIntoViewIfNeeded();
      await shot(page, width === 390 ? "draft-mobile" : "draft");
      if (prior) return;
      await expect(page.getByRole("button", { name: "开始切片" })).toHaveCSS(
        "color",
        "rgb(255, 255, 255)",
      );
      await save.click();
      await expect(
        page.getByRole("button", { name: "已存到任务中心" }),
      ).toBeDisabled();
      expect(calls).toEqual(["POST " + id, "GET " + id]);
      expect(
        await page
          .locator(".slicing")
          .evaluate((e) => e.scrollWidth - e.clientWidth),
      ).toBeLessThan(2);
      await expect(page.locator("body")).not.toContainText("not for display");
    },
  );
}

for (const mobile of [false, true]) {
  const screen = mobile ? "phone" : "desktop";
  test("studio readiness • queue and drafts " + screen, async ({page}) => {
    await page.setViewportSize(mobile ? {width:390,height:844} : {width:1360,height:900});
    const s = {...state(), localWrites:true, readinessKey:group};
    let checks = 0;
    await page.route("**/manage/studio/readiness", r => {
      expect(r.request().method()).toBe("GET");
      checks++;
      return r.fulfill({json:{ready:true, readinessKey:group, revision:s.revision,
        localWrites:true, quorumObserved:!s.readOnly}});
    });
    const panel = await tasks(page, s, false, mobile);
    const remove = panel.getByRole("button", {name:"移除 相机热靴保护盖"});
    await expect(remove).toBeEnabled();
    if (!prior) await expect.poll(() => checks).toBeGreaterThan(0);
    const down = Date.now();
    s.readOnly = true;
    if (capture) await page.waitForTimeout(1250);
    await shot(page, "loss-" + screen);
    await expect(remove).toBeDisabled({timeout:prior ? 6500 : 1700});
    const detected = Date.now()-down;
    if (!prior) await expect(panel.getByRole("status")).toContainText("队列暂时只读");
    await panel.getByText("计算与草稿").click();
    await expect(panel.getByText("取消计算")).toBeEnabled();
    await expect(panel.getByText("继续切片")).toBeEnabled();
    await expect(panel).not.toContainText("只读");
    await shot(page, "local-" + screen);
    await panel.locator('[aria-pressed="false"]').filter({hasText:"队列"}).first().click();
    const up = Date.now();
    s.readOnly = false;
    s.revision++;
    if (capture) await page.waitForTimeout(1850);
    await shot(page, "back-" + screen);
    await expect(remove).toBeEnabled({timeout:prior ? 6500 : 2100});
    const recovered = Date.now()-up;
    console.log(JSON.stringify({screen,detected,recovered,checks}));
    await expect(panel).not.toContainText("只读");
    expect(s.posts).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}

test("studio readiness • missing local response, delayed board and revoked access", async ({page}) => {
  test.skip(!!prior);
  const s = {...state(), localWrites:true, readinessKey:group};
  let failure = 0;
  let count = 0;
  await page.route("**/manage/studio/readiness", r => {
    count++;
    return failure ? r.fulfill({status:failure}) : r.fulfill({json:{
      ready:true, readinessKey:group, revision:s.revision, localWrites:true, quorumObserved:!s.readOnly,
    }});
  });
  const panel = await tasks(page, s);
  await panel.getByRole("button", {name:"移除 相机热靴保护盖"}).click();
  const confirm = page.getByRole("dialog").getByText("确认移除");
  await expect(confirm).toBeEnabled();
  await expect.poll(() => count).toBeGreaterThan(0);
  failure = 502;
  await expect(confirm).toBeDisabled({timeout:1800});
  failure = 0;
  s.readOnly = true;
  await expect(page.getByRole("dialog").getByRole("status")).toContainText("等待其他主机");
  s.revision++;
  s.readOnly = false;
  let release!: () => void;
  const held = new Promise<void>(resolve => {release=resolve});
  let requested = false;
  await page.route(/\/manage\/studio\/tasks\?/, async r => {
    requested = true;
    await held;
    return r.fallback();
  });
  try {
    await expect.poll(() => requested).toBe(true);
    await expect(confirm).toBeDisabled();
    failure = 403;
    await expect(panel).toContainText("访问权限已失效", {timeout:2000});
    await expect(page.getByRole("dialog")).toHaveCount(0);
  } finally {
    release();
  }
  await expect(panel).not.toContainText("相机热靴保护盖");
  expect(s.posts).toEqual([]);
});

test("studio readiness • a changed identity closes a pending edit", async ({page}) => {
  test.skip(!!prior);
  const s = {...state(),localWrites:true,readinessKey:group};
  await page.route("**/manage/studio/readiness", r => r.fulfill({json:{
    ready:true, readinessKey:s.readinessKey, revision:s.revision, localWrites:true, quorumObserved:true,
  }}));
  const panel = await tasks(page, s);
  await panel.getByRole("button",{name:"移除 相机热靴保护盖"}).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  s.readinessKey = version;
  s.scope = version;
  s.devices = [];
  s.revision = 1;
  await expect(page.getByRole("dialog")).toHaveCount(0,{timeout:2000});
  await expect(panel).toContainText("还没有可用的打印机");
  expect(s.posts).toEqual([]);
});

test("studio readiness • permission settings and local verification", async ({page}) => {
  await page.setViewportSize({width:1360,height:920});
  const {map} = await studioFixture(page, {automatic:true});
  const members = fixture.map((member, i) => ({
    ...member, domain:["家","工作室","办公室"][i], voter:true, authorized:true,
    revision:116, caughtUp:true,
  }));
  const health = {
    enabled:true, ready:true, local:mac, localWrites:true, version, epoch:3, revision:116,
    readinessKey:group, quorumObserved:true, domainRevision:1, majority:2, members,
    placement:{automatic:true,distinct:3,correlated:[],pending:false}, profiles:[], unresolved:0,
    replicas:{listed:42,present:42,checked:42,complete:116,recovered:42,protected:42,
      verifiedAt:now-90,verifiedRevision:116},
  };
  const requests: string[] = [];
  let manifests=0;
  await page.route("**/manage/studio/**", r => {
    const path = new URL(r.request().url()).pathname.split("/").pop();
    if (r.request().method() !== "GET") requests.push(path ?? "");
    if (path === "replicas") manifests++;
    return r.fulfill({json: path === "health" || path === "readiness" ? health : []});
  });
  await map.getByRole("button",{name:/运行状况/}).click();
  const area = page.locator(".protection").first();
  const edit = area.getByText("划分故障域");
  await expect(edit).toBeEnabled();
  await area.evaluate(e => e.scrollIntoView({block:"start"}));
  health.quorumObserved = false;
  if (capture) await page.waitForTimeout(1250);
  await shot(page,"protection");
  if (prior) return;
  await expect(edit).toBeDisabled({timeout:1600});
  await expect(area.getByRole("status")).toContainText("仍可核验本机副本");
  await expect(area.getByText("独立核验本机")).toBeEnabled();
  expect(manifests).toBe(1);
  health.quorumObserved = true;
  await expect(edit).toBeEnabled({timeout:2200});
  await edit.click();
  const domain = area.getByLabel("Mac的故障域");
  await domain.fill("临时工作间");
  health.quorumObserved = false;
  await expect(area.getByText("保存故障域")).toBeDisabled({timeout:1600});
  await expect(domain).toHaveValue("临时工作间");
  health.revision++;
  health.quorumObserved = true;
  await expect(area.getByText("保存故障域")).toBeEnabled({timeout:2200});
  await expect(domain).toHaveValue("临时工作间");
  health.readinessKey = version;
  health.epoch++;
  await expect(domain).toHaveCount(0,{timeout:2000});
  await expect(edit).toBeEnabled();
  expect(requests).toEqual([]);
});
