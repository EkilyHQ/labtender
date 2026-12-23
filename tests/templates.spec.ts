import { test, expect, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";

test.use({ baseURL: "http://127.0.0.1:18186" });

async function library(page: Page) {
  await page.goto("/#settings");
  await page.getByRole("button", { name: "添加设备", exact: true }).click();
  await page.getByRole("button", { name: "管理模板", exact: true }).click();
  const panel = page.getByRole("region", { name: "设备模板", exact: true });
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
  const devices = page.getByRole("region", { name: "设备配置" });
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
  await page.getByRole("button", { name: "管理模板", exact: true }).click();
  await expect(panel.getByRole("button", { name: "删除模板" })).toBeDisabled();
  const downloading = page.waitForEvent("download");
  await panel.getByRole("button", { name: "导出模板" }).click();
  const file = await downloading;
  const saved = JSON.parse(await readFile(await file.path(), "utf8"));
  expect(Object.keys(saved).sort()).toEqual([
    "category",
    "driver",
    "interval",
    "metrics",
    "name",
    "schemaVersion",
  ]);
  expect(JSON.stringify(saved)).not.toMatch(
    /192\.168|Room one|\/example|never-export|23\.5/,
  );
  await page
    .locator("dialog.option-sheet[open] .bar")
    .getByRole("button", { name: "关闭", exact: true })
    .click();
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
  await expect(
    panel.getByRole("radiogroup", { name: "连接方式" }),
  ).toBeDisabled();
  await expect(panel.getByRole("radio", { name: "Bambu LAN" })).toBeDisabled();
  await panel.getByLabel("设备分类").fill("实验区");
  page.once("dialog", (dialog) => dialog.accept());
  await panel.getByRole("button", { name: "保存模板" }).click();
  await expect(panel.getByText("模板已保存")).toBeVisible();
  await page
    .locator("dialog.option-sheet[open] .bar")
    .getByRole("button", { name: "关闭", exact: true })
    .click();
  await expect(page.getByRole("button", { name: "实验区总览" })).toBeVisible();
  await page.locator(".map-leaf").filter({ hasText: "Room one" }).click();
  page.once("dialog", (dialog) => dialog.accept());
  await devices.getByRole("button", { name: "移除设备" }).click();
  await expect(page.getByText("已移除")).toBeVisible();
  await page.getByRole("button", { name: "添加设备", exact: true }).click();
  await page.getByRole("button", { name: "管理模板", exact: true }).click();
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
    ...JSON.parse(await readFile("templates/bambu-a1.json", "utf8")),
    name: "Desk A1",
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
  await page.getByRole("button", { name: "添加设备", exact: true }).click();
  await page.getByRole("button", { name: "管理模板", exact: true }).click();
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
            schemaVersion: 3,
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
      await page.getByRole("button", { name: "返回设备配置" }).click();
      await page.getByRole("button", { name: "管理模板", exact: true }).click();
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
  const devices = page.getByRole("region", { name: "设备配置" });
  await page.getByRole("button", { name: "添加设备", exact: true }).click();
  await devices.getByLabel("设备名称").fill("Test");
  await devices.getByLabel("IP 地址").fill("192.168.1.219");
  await devices.getByLabel("序列号").fill("MOCK88888");
  await devices.getByLabel("访问码").fill("onlytest");
  await devices.getByRole("combobox").selectOption("princiao-smart-2-pro");
  await expect(devices.getByLabel("访问码")).toHaveCount(0);
  const request = page.waitForRequest("**/manage/test");
  await devices.getByRole("button", { name: "测试连接" }).click();
  expect((await request).postDataJSON()).toEqual({
    templateId: "princiao-smart-2-pro",
    host: "192.168.1.219",
    name: "Test",
    version: expect.any(String),
  });
  await expect(devices.locator(".checks")).toContainText(/设备身份\s*通过/);
  await expect(devices.locator(".checks")).toContainText(/IPP 状态\s*通过/);
  await devices.getByRole("combobox").selectOption("bambu-a1");
  await expect(devices.getByLabel("访问码")).toHaveValue("");
  await expect(devices.getByLabel("序列号")).toHaveValue("");
});
test("panel choices only change the layout and preserve printer jobs", async ({
  page,
}) => {
  await page.route("**/api/v1/events*", (r) => r.abort());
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
  const devices = page.getByRole("region", { name: "设备配置" });
  await page.getByRole("button", { name: "添加设备", exact: true }).click();
  await devices.getByRole("combobox").selectOption("bambu-x2d");
  await devices.getByLabel("设备名称").fill("Workshop 2");
  await devices.getByLabel("IP 地址").fill("192.168.1.221");
  await devices.getByRole("button", { name: "管理模板" }).click();
  const panel = page.getByRole("region", { name: "设备模板", exact: true });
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
  await page.route("**/api/v1/events*", (r) => r.abort());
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
  await expect(page.locator(".device .badge")).toHaveText("待更新");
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

const models = [
  { key: "bambu-a1", protocol: "Bambu LAN", model: "A1", count: 1 },
  { key: "bambu-x2d", protocol: "Bambu LAN", model: "X2D", count: 2 },
  {
    key: "princiao-smart-2-pro",
    protocol: "IPP",
    model: "Smart 2 Pro",
    count: 3,
  },
];
for (const { key, protocol, model, count } of models) {
  test(
    "build " + key + " by hand, deploy and export the exact recipe",
    async ({ page }) => {
      const panel = await library(page);
      const shipped = JSON.parse(
        await readFile("templates/" + key + ".json", "utf8"),
      );
      await panel
        .locator(".item")
        .filter({ hasText: shipped.name })
        .first()
        .click();
      await panel.getByRole("button", { name: "查看 JSON" }).click();
      expect(
        JSON.parse(await panel.getByLabel("模板 JSON").innerText()),
      ).toEqual(shipped);
      await panel.getByText("协议规则", { exact: false }).first().click();
      await expect(panel.locator("details[open] dd").first()).toBeVisible();
      await panel.getByRole("button", { name: "新建模板" }).click();
      await panel.getByRole("radio", { name: protocol, exact: true }).check();
      const name = "重建模板 " + count;
      await panel.getByLabel("模板名称").fill(name);
      await panel.getByLabel("设备型号").fill(model);
      await panel.getByRole("switch", { name: "自动发现设备" }).click();
      if (shipped.discovery.models) {
        await panel
          .getByLabel("广播型号")
          .fill(shipped.discovery.models.join(","));
      }
      // Rebuild from independent choices, with neither a preset nor an import.
      const choose = async (k: string, v: string) => {
        await panel.locator('[data-option="' + k + '"] select').selectOption(v);
      };
      if (key === "bambu-a1") {
        await choose("camera", "tls-jpeg");
        await choose("files", "ftps");
        await choose("feeder", "ams-lite");
        await choose("external", "tracked");
        await expect(
          panel.locator('[data-option="remaining"] select'),
        ).toBeDisabled();
      } else if (key === "bambu-x2d") {
        await choose("camera", "rtsps");
        await choose("files", "internal");
        await choose("frame", "enclosed");
        await choose("tools", "dual");
        await choose("chamber", "true");
        await choose("auxFans", "true");
        await choose("feeder", "ams");
        await choose("remaining", "true");
        await choose("amsEnvironment", "true");
      } else if (key === "princiao-smart-2-pro") {
        await panel.getByLabel("厂商（MFG）").fill("Princiao");
      } else {
        await expect(panel.getByLabel("运行状态列")).toHaveValue("5");
      }
      await expect(panel.locator(".matches")).toContainText(shipped.name);
      await panel.getByRole("button", { name: "保存模板" }).click();
      await expect(panel.getByText("模板已保存")).toBeVisible();
      const downloaded = page.waitForEvent("download");
      await panel.getByRole("button", { name: "导出模板" }).click();
      const file = JSON.parse(
        await readFile(await (await downloaded).path(), "utf8"),
      );
      expect(file).toEqual({ ...shipped, name });
      expect(file).not.toHaveProperty("profile");
      await panel.getByRole("button", { name: "用此模板添加设备" }).click();
      const d = page.getByRole("region", { name: "设备配置" });
      await d.getByLabel("设备名称").fill("自建 " + count);
      await d.getByLabel("IP 地址").fill("192.168.1." + (180 + count));
      if (protocol === "Bambu LAN") {
        await d.getByLabel("序列号").fill("SERIAL000" + count);
        await d.getByLabel("访问码").fill("FAKE1234");
      } else await expect(d.locator("[type=password]")).toHaveCount(0);
      await d.getByRole("button", { name: "测试连接" }).click();
      await expect(d.locator(".checks b").first()).toHaveText("通过");
      await d.getByRole("button", { name: "保存配置" }).click();
      await expect(d.getByText("已保存")).toBeVisible();
      await page
        .locator("dialog.option-sheet[open] .bar")
        .getByRole("button", { name: "关闭", exact: true })
        .click();
      const entry = page.locator(".entry").filter({ hasText: "自建 " + count });
      await entry.click();
      await expect(
        page.getByRole("heading", { name: "自建 " + count, exact: true }),
      ).toBeVisible();
      if (protocol === "Bambu LAN") {
        await expect(page.locator(".camera")).toHaveCount(1);
        await expect(page.locator(".filament")).toHaveCount(1);
        await expect(page.locator(".temperature-card")).toHaveCount(1);
        await expect(page.locator(".filament")).toContainText(
          count === 1 ? "AMS Lite" : "AMS 1",
        );
        if (count === 1)
          await expect(page.locator(".task-progress")).toContainText("68%");
      } else if (protocol === "IPP") {
        await expect(page.locator(".photo-tasks")).toBeVisible();
        await expect(page.locator("main")).toContainText("300dpi");
      } else {
        await expect(page.locator("main")).toContainText("空闲");
      }
    },
  );
}

test("visible comparison tracks hardware, panel and report mapping, including a v1 import", async ({
  page,
}) => {
  const t = await library(page);
  await t.getByRole("button", { name: "新建模板" }).click();
  await t.getByRole("radio", { name: "Bambu LAN" }).check();
  await t.getByLabel("模板名称").fill("核对打印机");
  await t.getByLabel("设备型号").fill("A1");
  await t.locator(".changes summary").click();
  const differences = t.locator(".changes tbody");
  await expect(differences).toContainText("FTPS · 990");
  await expect(differences).toContainText("TLS JPEG");
  await t
    .locator(".starter")
    .getByRole("button", { name: "Bambu Lab A1" })
    .click();
  await expect(t.getByLabel("模板名称")).toHaveValue("核对打印机");
  await expect(t.locator(".matches")).toContainText("Bambu Lab A1");
  await t.getByText("打印数据映射", { exact: false }).first().click();
  const pct = t.locator('[data-binding="progress"] input');
  await pct.fill("custom_pc");
  await t.locator(".changes summary").click();
  await expect(differences).toContainText("mc_percent");
  await expect(differences).toContainText("custom_pc");
  await pct.fill("mc_percent");
  await expect(t.locator(".matches")).toBeVisible();
  await t.getByRole("button", { name: "取消" }).click();
  const old = {
    schemaVersion: 1,
    profile: "bambu-x2d",
    panels: ["temperature", "materials"],
    name: "历史模板",
  };
  await t.getByLabel("选择模板文件").setInputFiles({
    name: "legacy.json",
    mimeType: "application/json",
    buffer: Buffer.from(JSON.stringify(old)),
  });
  await expect(t.getByLabel("设备型号")).toHaveValue("X2D");
  await expect(t.locator('[data-option="camera"] select')).toHaveValue("rtsps");
  await expect(t.getByLabel("现场画面")).not.toBeChecked();
  await t.locator(".changes summary").click();
  await expect(differences.locator("tr")).toHaveCount(1);
  await expect(differences).toContainText("隐藏");
  await t.getByRole("button", { name: "查看 JSON" }).click();
  const value = JSON.parse(await t.getByLabel("模板 JSON").innerText());
  expect(value).toEqual({
    ...JSON.parse(await readFile("templates/bambu-x2d.json", "utf8")),
    name: "历史模板",
    panels: old.panels,
  });
});

test("custom discovery is imported and unsafe nested config is rejected before upload", async ({
  page,
}) => {
  const diy = JSON.parse(await readFile("examples/studio-meter.json", "utf8"));
  const previews: unknown[] = [];
  page.on("request", (r) => {
    if (r.url().endsWith("/manage/templates/preview"))
      previews.push(r.postDataJSON());
  });
  await library(page);
  const input = page.getByLabel("选择模板文件");
  const file = { name: "meter.json", mimeType: "application/json" };
  await input.setInputFiles({
    ...file,
    buffer: Buffer.from(
      JSON.stringify({
        ...diy,
        discovery: { ...diy.discovery, password: "secret" },
      }),
    ),
  });
  await expect(page.getByText(/模板含有不支持的字段/)).toBeVisible();
  expect(previews).toHaveLength(0);
  await input.setInputFiles({
    ...file,
    buffer: Buffer.from(JSON.stringify(diy)),
  });
  await expect(page.getByLabel("名称前缀")).toHaveValue("Studio Meter");
  await expect(page.getByLabel("mDNS 服务类型")).toHaveValue("_http._tcp");
  expect(previews).toHaveLength(1);
});
