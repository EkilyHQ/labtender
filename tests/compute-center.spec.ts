import { test, expect } from "@playwright/test";
import {
  fixture,
  center,
  reports,
  supplies,
  manual,
  original,
  digest,
  node,
  missing,
} from "./computeFixture";

test.use({ timezoneId: "Asia/Taipei", reducedMotion: "reduce" });
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});
for (const width of [320, 1360]) {
  test(
    "计算中心按发起主机计数，解释等待并保护本机限制 " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 850 });
      const model = center();
      await fixture(page, model);
      let posts = 0;
      await page.route("**/manage/compute/limits", (r) => {
        expect(r.request().headers()["x-labtender"]).toBe("manage");
        const values = r.request().postDataJSON();
        expect(values).toEqual({
          maxCpu: 70,
          minDisk: 600,
          minMemory: 128,
          offload: false,
        });
        if (++posts === 1)
          return r.fulfill({ status: 409, json: { detail: "正在计算" } });
        model.limits = values;
        return r.fulfill({ json: values });
      });
      await page.goto("/#settings");
      const map = page.locator(".topology");
      const button = map.getByRole("button", { name: "计算中心" });
      await button.click();
      const root = map.locator(".center");
      await expect(root.locator(".metrics strong")).toHaveText([
        "734",
        "1",
        "1",
        "46",
      ]);
      await expect(root).toContainText("已等 23 分钟");
      await expect(root).toContainText("37 分钟后降至 300 分");
      await expect(root).toContainText("可用内存不足");
      await expect(root).toContainText("参考 12 次执行");
      await expect(root).toContainText("离线");
      await expect(root.locator("progress")).toHaveAttribute("value", "64");
      await root.getByRole("button", { name: "树莓派 3" }).click();
      await expect(
        page.getByRole("dialog", { name: "主机详情" }),
      ).toContainText("树莓派 3");
      await page.keyboard.press("Escape");
      await root.getByRole("button", { name: "本机限制" }).click();
      await root.getByLabel(/CPU 负载上限/).fill("70");
      await root.getByRole("checkbox").uncheck();
      await root.getByRole("button", { name: "保存限制" }).click();
      await expect(root).toContainText("任务结束后");
      await expect(root.getByLabel(/CPU 负载上限/)).toHaveValue("70");
      await root.getByRole("button", { name: "保存限制" }).click();
      await expect(root).toContainText("已保存本机限制");
      expect(posts).toBe(2);
      expect(
        await root.evaluate((e) => e.scrollWidth - e.clientWidth),
      ).toBeLessThanOrEqual(1);
      await map.getByRole("button", { name: "拓扑", exact: true }).click();
      await expect(root).toHaveCount(0);
      await expect(map.locator(".map-host")).toHaveCount(4);
    },
  );
}
test("无计算任务、离线与读取失败分别展示", async ({ page }) => {
  await fixture(page);
  const summary = {
    status: "online",
    node: "a".repeat(32),
    name: "本机",
    transport: "local",
    summary: {
      cpu: null,
      memory: null,
      scores: null,
      current: null,
      available: null,
      capabilities: [],
      reason: "未启用计算插件",
      today: 0,
      reused: 0,
      tasks: [],
    },
  };
  let failed = true;
  await page.route("**/manage/compute/center", (r) =>
    failed
      ? r.fulfill({ status: 503 })
      : r.fulfill({
          json: {
            hosts: [
              summary,
              { status: "unsupported", node, name: "旧版", transport: "lan" },
            ],
            editable: false,
          },
        }),
  );
  await page.goto("/#settings");
  await page.getByRole("button", { name: "计算中心" }).click();
  const root = page.locator(".topology .center");
  await expect(root).toContainText("无法读取计算状态");
  failed = false;
  await root.getByRole("button", { name: "重试" }).click();
  await expect(root).toContainText("暂无计算任务");
  await expect(root).toContainText("尚未报告计算能力");
  await expect(root.locator(".metrics strong")).toHaveText([
    "—",
    "0",
    "0",
    "0",
  ]);
  await expect(root.getByText("本机限制")).toHaveCount(0);
});
test("待关联盘在所属节点核对，只有明确选盘确认才写入", async ({ page }) => {
  await fixture(page);
  const { all, state } = await reports(page);
  const writes: string[] = [];
  await page.route("**/manage/history-links/confirm", (r) => {
    const data = r.request().postDataJSON();
    expect(data).toEqual({
      record: 27,
      revision: missing.revision,
      token: "review",
      sha256: digest,
      plate: 2,
      confirm: true,
    });
    expect(r.request().url()).toContain("/peer/" + node + "/");
    writes.push("confirm");
    all.unlinked = 0;
    state.rows = [];
    return r.fulfill({ json: { linked: true, ...data } });
  });
  await page.goto("/");
  const open = page.getByRole("button", { name: "1 盘待关联切片" });
  await open.click();
  const dialog = page.getByRole("dialog", { name: "关联历史切片" });
  await dialog.getByLabel("历史任务主机").selectOption(node);
  await dialog.getByLabel("搜索切片").fill("notfound");
  await expect(dialog).toContainText("未找到匹配");
  await dialog.getByLabel("搜索切片").clear();
  await dialog.locator(".files button").click();
  await expect(dialog).toContainText(digest);
  const confirm = dialog.getByRole("button", { name: "确认关联并补算" });
  await expect(confirm).toBeDisabled();
  expect(writes).toEqual([]);
  await dialog.getByLabel(/打印盘/).selectOption("2");
  await confirm.click();
  await expect(dialog).toContainText("已关联第 2 盘");
  await expect(dialog).toContainText("没有待关联");
  await page.keyboard.press("Escape");
  expect(writes).toEqual(["confirm"]);
  await expect(open).toHaveCount(0);
  await page.getByRole("button", { name: "战报明细" }).click();
  await expect(page.locator(".extra")).toContainText("6.65 – ¥6.88");
});
test("上传错误原件后可重选且不改历史", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await fixture(page);
  await reports(page);
  let count = 0;
  await page.route("**/manage/history-links/upload?*", (r) => {
    expect(r.request().headers()["x-labtender-filename"]).toBe(
      encodeURIComponent(original.name),
    );
    if (++count === 1)
      return r.fulfill({
        status: 409,
        json: { detail: "文件与原任务机型不符" },
      });
    return r.fulfill({
      json: { ...original, token: "t", model: "A1", plates: [1] },
    });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "1 盘待关联切片" }).click();
  const dialog = page.getByRole("dialog", { name: "关联历史切片" });
  const file = {
    name: original.name,
    mimeType: "application/octet-stream",
    buffer: Buffer.from("fixture"),
  };
  await dialog.locator("input[type=file]").setInputFiles(file);
  await expect(dialog).toContainText("文件与原任务机型不符");
  await dialog.locator("input[type=file]").setInputFiles(file);
  await expect(dialog).toContainText(digest);
  expect(
    await dialog
      .locator(".body")
      .evaluate((e) => e.scrollWidth - e.clientWidth),
  ).toBeLessThanOrEqual(1);
  await dialog.getByText("重新选择").click();
  await expect(dialog.locator(".files")).toBeVisible();
  expect(count).toBe(2);
});
test("登记手动卷并显示切片余量和独立卷价", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 840 });
  await page.goto("/#materials");
  await page.getByRole("button", { name: "卷重与余量" }).click();
  const dialog = page.getByRole("dialog", { name: "卷重与余量" });
  await dialog.getByLabel("选择耗材卷").selectOption("");
  const id = "TEST-ROLL-17";
  await dialog.getByLabel("无标签卷编号").fill(id);
  await dialog.getByLabel("初始净重").fill("750");
  await dialog.getByRole("button", { name: "保存净重" }).click();
  await expect(dialog).toContainText("已保存初始净重");
  await expect(dialog).toContainText("750 g");
  await expect(dialog.getByLabel("每卷价格（元）")).toBeEnabled();
  await expect(dialog.getByLabel("每卷净重（克）")).toBeEnabled();
  expect(
    await dialog
      .locator(".body")
      .evaluate((e) => e.scrollWidth - e.clientWidth),
  ).toBeLessThanOrEqual(1);
  await dialog.getByLabel("初始净重").clear();
  await dialog.getByRole("button", { name: "清除净重" }).click();
  await expect(dialog).toContainText("已清除初始净重");
});
test("历史任务区分切片、开印选择和上报，手动登记遵守 revision", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 840 });
  await fixture(page);
  const record = await supplies(page);
  const posts: string[] = [];
  await page.route("**/manage/history-links/4/feeds?device=a1", (r) => {
    const data = r.request().postDataJSON();
    expect(data).toEqual({
      revision: record.revision,
      seq: 2,
      tag: posts.length ? manual : "",
      confirm: true,
    });
    posts.push(data.tag);
    const c = record.events[1];
    c.manual = !!data.tag;
    c.feed.tag = data.tag;
    record.revision = "new";
    return r.fulfill({ json: { saved: true } });
  });
  await page.goto("/#a1");
  await page.locator(".history-line").filter({ hasText: "收纳盒底座" }).click();
  await page.getByRole("button", { name: "供料记录" }).click();
  const dialog = page.locator(".task-dialog");
  await expect(dialog).toContainText("按层内时间估算");
  await expect(dialog).toContainText("24 g · 约 ¥2.16");
  await expect(dialog).toContainText("外置 1 / 喷嘴 1");
  await expect(dialog).toContainText("同路换卷");
  await expect(dialog).toContainText("83% → 84%");
  await expect(dialog).toContainText("PLA-07 · 手动");
  await dialog.getByText("修改登记").click();
  await dialog.getByLabel("选择实际耗材卷").selectOption("");
  await dialog.getByRole("button", { name: "确认撤销" }).click();
  await expect(dialog).toContainText("已撤销");
  await dialog.getByText("登记用卷").click();
  await dialog.getByLabel("选择实际耗材卷").selectOption(manual);
  await dialog.getByRole("button", { name: "确认登记" }).click();
  await expect(dialog).toContainText("已登记这次供料");
  expect(posts).toEqual(["", manual]);
  expect(
    await dialog
      .locator(".supplies")
      .evaluate((e) => e.scrollWidth - e.clientWidth),
  ).toBeLessThanOrEqual(1);
});
