import { test, expect, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";

test.use({ baseURL: "http://127.0.0.1:18186" });

async function library(page: Page) {
  await page.goto("/#settings");
  await page.getByRole("tab", { name: "设备模板" }).click();
  const panel = page.getByRole("tabpanel", { name: "设备模板" });
  await expect(panel.getByRole("button", { name: "新建模板" })).toBeEnabled();
  return panel;
}

test("generic template drives a saved instance, live category and detail", async ({
  page,
}) => {
  const panel = await library(page);
  await panel.getByRole("button", { name: "新建模板" }).click();
  await panel.getByLabel("模板名称").fill("Room meter");
  await panel.getByRole("button", { name: "添加字段" }).click();
  await panel.getByLabel("字段 3 名称").fill("样本");
  await panel.getByLabel("字段 3 路径").fill("x.0.sample");
  await panel.getByRole("button", { name: "上移字段 3" }).click();
  await expect(panel.getByLabel("字段 2 名称")).toHaveValue("样本");
  await panel.getByText("用示例 JSON 预览").click();
  await panel
    .getByLabel("示例 JSON")
    .fill(JSON.stringify({ data: { temperature: 0 }, x: [{ sample: false }] }));
  await panel.getByRole("button", { name: "预览字段" }).click();
  await expect(panel.locator(".preview strong")).toHaveText([
    "0 °C",
    "否",
    "—",
  ]);
  await panel.getByLabel("示例 JSON").fill("{}");
  await expect(panel.locator(".preview")).toHaveCount(0);
  await panel.getByRole("button", { name: "预览字段" }).click();
  await expect(panel.getByText(/未匹配到/)).toBeVisible();
  await panel
    .getByLabel("示例 JSON")
    .fill('{"data":{"temperature":23.5},"unused":"never-export"}');
  await panel.getByRole("button", { name: "保存模板" }).click();
  await expect(panel.getByText("模板已保存")).toBeVisible();
  await panel.getByRole("button", { name: "用此模板添加设备" }).click();
  const devices = page.getByRole("tabpanel", { name: "设备管理" });
  const picker = devices.getByRole("combobox");
  await expect(picker.locator("option:checked")).toHaveText("Room meter");
  await expect(devices.locator("input[type=password]")).toHaveCount(0);
  await devices.getByLabel("设备名称").fill("Room one");
  await devices.getByLabel("IP 地址").fill("192.168.1.166");
  await devices.getByLabel("只读路径").fill("/example");
  await devices.getByRole("button", { name: "测试连接" }).click();
  await expect(devices.locator(".checks b")).toHaveText(["通过", "通过"]);
  await devices.getByRole("button", { name: "保存配置" }).click();
  await expect(devices.getByText("已保存")).toBeVisible();
  await page.getByRole("tab", { name: "设备模板" }).click();
  await expect(panel.getByRole("button", { name: "删除模板" })).toBeDisabled();
  const downloading = page.waitForEvent("download");
  await panel.getByRole("button", { name: "导出模板" }).click();
  const file = await downloading;
  const saved = JSON.parse(await readFile(await file.path(), "utf8"));
  expect(Object.keys(saved).sort()).toEqual([
    "category",
    "interval",
    "metrics",
    "name",
    "profile",
    "schemaVersion",
  ]);
  expect(JSON.stringify(saved)).not.toMatch(
    /192\.168|Room one|\/example|never-export|23\.5/,
  );
  await expect(
    page.getByRole("button", { name: "环境监测总览" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "环境监测总览" }).click();
  await expect(page.locator(".summary")).not.toContainText("打印中");
  await expect(page.locator(".device")).toHaveCount(1);
  await expect(page.locator(".device")).toContainText("24.6 °C");
  await expect(page.locator(".device")).toContainText("53 %");
  await page.locator(".device").click();
  await expect(page.locator(".generic-detail")).toContainText("Room meter");
  await expect(page.locator("main")).not.toContainText("打印任务");
  await expect(page.locator("main .camera")).toHaveCount(0);
  await page.reload();
  await expect(page.locator(".generic-detail strong")).toHaveText([
    "24.6 °C",
    "—",
    "53 %",
  ]);
  await page.getByRole("button", { name: "返回环境监测总览" }).click();
  await page.getByRole("button", { name: "收起环境监测" }).click();
  await page.reload();
  await expect(
    page.getByRole("button", { name: "展开环境监测" }),
  ).toBeVisible();
  await library(page);
  await panel.getByRole("button", { name: /Room meter/ }).click();
  await panel.getByRole("button", { name: "编辑模板" }).click();
  await expect(panel.getByLabel("连接方式")).toBeDisabled();
  await panel.getByLabel("设备分类").fill("实验区");
  page.once("dialog", (dialog) => dialog.accept());
  await panel.getByRole("button", { name: "保存模板" }).click();
  await expect(panel.getByText("模板已保存")).toBeVisible();
  await expect(page.getByRole("button", { name: "实验区总览" })).toBeVisible();
  await page.getByRole("tab", { name: "设备管理" }).click();
  await devices.getByRole("button", { name: /Room one/ }).click();
  page.once("dialog", (dialog) => dialog.accept());
  await devices.getByRole("button", { name: "移除设备" }).click();
  await expect(devices.getByText("已移除")).toBeVisible();
  await page.getByRole("tab", { name: "设备模板" }).click();
  page.once("dialog", (dialog) => dialog.accept());
  await panel.getByRole("button", { name: "删除模板" }).click();
  await expect(panel.getByText("模板已删除")).toBeVisible();
});

test("copy a profile, export and import as a new draft with no overwrite", async ({
  page,
}) => {
  const panel = await library(page);
  await panel.getByRole("button", { name: /Bambu Lab A1/ }).click();
  await expect(panel.getByRole("button", { name: "删除模板" })).toHaveCount(0);
  await panel.getByRole("button", { name: "复制模板" }).click();
  await panel.getByLabel("模板名称").fill("Desk A1");
  await panel.getByLabel("现场画面").uncheck();
  await panel.getByRole("button", { name: "保存模板" }).click();
  await expect(panel.getByText("模板已保存")).toBeVisible();
  const download = page.waitForEvent("download");
  await panel.getByRole("button", { name: "导出模板" }).click();
  const filename = await (await download).path();
  const file = JSON.parse(await readFile(filename, "utf8"));
  expect(file).toEqual({
    schemaVersion: 1,
    name: "Desk A1",
    profile: "bambu-a1",
    panels: ["temperature", "materials"],
  });
  await panel.getByLabel("选择模板文件").setInputFiles({
    name: "desk.json",
    mimeType: "application/json",
    buffer: Buffer.from(JSON.stringify(file)),
  });
  await expect(panel.getByLabel("模板名称")).toHaveValue("Desk A1 副本");
  await expect(panel.getByLabel("现场画面")).not.toBeChecked();
  await expect(
    panel.locator(".item").filter({ hasText: "Desk A1" }),
  ).toHaveCount(1);
  await panel.getByRole("button", { name: "保存模板" }).click();
  await expect(
    panel.locator(".item").filter({ hasText: "Desk A1" }),
  ).toHaveCount(2);
  await page.reload();
  await page.getByRole("tab", { name: "设备模板" }).click();
  await expect(
    panel.locator(".item").filter({ hasText: "Desk A1" }),
  ).toHaveCount(2);
  await expect(
    panel.getByText("Bambu Lab A1", { exact: true }).first(),
  ).toBeVisible();
});

for (const width of [320, 390, 1268]) {
  test(
    "import guards and responsive template editing " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 830 });
      await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
      const panel = await library(page);
      const picker = panel.getByLabel("选择模板文件");
      for (const [text, issue] of [
        ["{", /无法读取 JSON/],
        [
          JSON.stringify({
            schemaVersion: 2,
            name: "Test",
            profile: "bambu-a1",
          }),
          /不支持的模板版本/,
        ],
        [
          JSON.stringify({
            schemaVersion: 1,
            name: "Test",
            profile: "bambu-a1",
            code: "unsafe",
          }),
          /不支持的字段/,
        ],
        [" ".repeat(32769), /32 KB/],
      ] as const) {
        await picker.setInputFiles({
          name: "invalid.json",
          mimeType: "application/json",
          buffer: Buffer.from(text),
        });
        await expect(panel.getByRole("alert")).toContainText(issue);
        await expect(panel.getByRole("alert")).not.toContainText("unsafe");
      }
      await panel.getByRole("button", { name: "新建模板" }).click();
      await panel.getByLabel("模板名称").fill("Desk");
      await panel.getByText("用示例 JSON 预览").click();
      await panel.getByRole("button", { name: "预览字段" }).click();
      await expect(panel.locator(".preview strong")).toHaveText([
        "24.6 °C",
        "53 %",
      ]);
      await panel.getByLabel("字段 1 路径").fill("bad()");
      await panel.getByRole("button", { name: "保存模板" }).click();
      await expect(panel.getByRole("alert")).toContainText("路径无效");
      await expect(panel.getByLabel("模板名称")).toHaveValue("Desk");
      await page.getByRole("tab", { name: "节点管理" }).click();
      await page.getByRole("tab", { name: "设备模板" }).click();
      await expect(panel.getByLabel("模板名称")).toHaveValue("Desk");
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(width);
      if (width < 741) {
        await panel.getByRole("button", { name: "模板列表" }).click();
        await expect(
          panel.getByRole("button", { name: "新建模板" }),
        ).toBeVisible();
      }
    },
  );
}
test("changing the connection family clears credentials and limits the payload", async ({
  page,
}) => {
  await page.goto("/#settings");
  const devices = page.getByRole("tabpanel", { name: "设备管理" });
  await devices.getByRole("button", { name: "添加设备" }).click();
  await devices.getByLabel("设备名称").fill("Test");
  await devices.getByLabel("IP 地址").fill("192.168.1.219");
  await devices.getByLabel("序列号").fill("MOCK88888");
  await devices.getByLabel("访问码").fill("onlytest");
  await devices.getByRole("combobox").selectOption("makera-cnc");
  await expect(devices.getByLabel("访问码")).toHaveCount(0);
  const request = page.waitForRequest("**/manage/test");
  await devices.getByRole("button", { name: "测试连接" }).click();
  expect((await request).postDataJSON()).toEqual({
    templateId: "makera-cnc",
    host: "192.168.1.219",
    name: "Test",
    version: expect.any(String),
  });
  await expect(devices.getByText("通过", { exact: true })).toBeVisible();
  await devices.getByRole("combobox").selectOption("bambu-a1");
  await expect(devices.getByLabel("访问码")).toHaveValue("");
  await expect(devices.getByLabel("序列号")).toHaveValue("");
});
test("panel choices only change the layout and preserve printer jobs", async ({
  page,
}) => {
  await page.route("**/api/v1/events", (r) => r.abort());
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    data.devices[0].panels = ["materials"];
    data.devices[2].panels = [];
    await r.fulfill({ json: data });
  });
  await page.goto("/#a1");
  await expect(page.locator(".filament")).toBeVisible();
  await expect(page.locator(".camera,.temperature-card")).toHaveCount(0);
  await expect(page.locator(".task-progress")).toContainText("68%");
  await page.goto("/#photo");
  await expect(page.locator(".photo-tasks")).toBeVisible();
  await expect(page.locator(".workspace .stack")).toHaveCount(0);
  await expect(page.locator(".past")).toHaveCount(3);
});
test("the current template opens from the device form without discarding typed name and address", async ({
  page,
}) => {
  await page.goto("/#settings");
  const devices = page.getByRole("tabpanel", { name: "设备管理" });
  await devices.getByRole("button", { name: "添加设备" }).click();
  await devices.getByRole("combobox").selectOption("bambu-x2d");
  await devices.getByLabel("设备名称").fill("Workshop 2");
  await devices.getByLabel("IP 地址").fill("192.168.1.221");
  await devices.getByRole("button", { name: "管理模板" }).click();
  const panel = page.getByRole("tabpanel", { name: "设备模板" });
  await expect(
    panel.getByRole("heading", { name: "Bambu Lab X2D" }),
  ).toBeVisible();
  await panel.getByRole("button", { name: "用此模板添加设备" }).click();
  await expect(devices.getByLabel("设备名称")).toHaveValue("Workshop 2");
  await expect(devices.getByLabel("IP 地址")).toHaveValue("192.168.1.221");
});
test("mobile custom category and expired links do not show other devices", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 820 });
  await page.route("**/api/v1/events", (r) => r.abort());
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    data.devices.push({
      name: "测试机位".repeat(12),
      id: "bench",
      kind: "generic",
      state: "UNKNOWN",
      connection: "stale",
      updated: null,
      online: false,
      categoryLabel: "实验室环境监测设备",
      categoryId: "group-0123456789abcdef",
      interval: 5,
      errors: ["未匹配到有效字段"],
      templateName: "温湿度计",
      metrics: [{ label: "读数", unit: "", value: null }],
    });
    await r.fulfill({ json: data });
  });
  await page.goto("/#type/group-0123456789abcdef");
  await expect(page.locator(".device")).toHaveCount(1);
  await expect(page.locator(".device .badge")).toHaveText("数据过期");
  await page.locator(".device").click();
  await expect(page.getByRole("alert")).toContainText("未匹配到有效字段");
  await expect(page.locator(".readings strong")).toHaveText("—");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
  await page.goto("/#type/group-0123456789abcdee");
  await expect(page.getByText("该类型暂无设备")).toBeVisible();
  await expect(page.locator(".device")).toHaveCount(0);
});
