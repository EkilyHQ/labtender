import { test, expect, type Page } from "@playwright/test";

import type { UpdateState } from "../src/templates";

// A refresh can still be fetching when the last UI assertion completes.
// Finish intercepted requests before Playwright disposes their responses.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const a1 = {
  driver: "bambu",
  host: "192.168.31.7",
  model: "N2S",
  serial: "EXAMPLE000012",
  templates: ["bambu-a1"],
};
const meter = {
  driver: "http-json",
  name: "Studio Meter 1",
  host: "192.168.31.61",
  port: 8009,
  service: "_http._tcp",
  templates: ["my-meter"],
};
const diy = {
  schemaVersion: 2,
  driver: "http-json",
  name: "室内传感器",
  category: "环境",
  interval: 15,
  metrics: [{ label: "温度", path: "temp", unit: "°C" }],
  discovery: {
    method: "mdns",
    service: "_http._tcp",
    namePrefix: "Studio Meter",
  },
};

async function fixture(page: Page, pinned = false, studio = false) {
  let catalog: UpdateState = {
    revision: 1,
    checking: false,
    checked: 0,
    error: "",
    automatic: true,
    peers: [{ node: "node-A", name: "北区工坊" }],
    sources: [],
    published: [],
  };
  let result: { devices: unknown[]; scanning: boolean; unavailable: string[] } =
    { devices: studio ? [{ ...a1, discoveryToken: "e".repeat(64) }] : [a1, meter], scanning: false, unavailable: [] };
  const requests: string[] = [];
  const changes: Record<string, unknown>[] = [];
  const checks: unknown[] = [];
  let fail = false;
  await page.route("**/manage/devices", async (route) => {
    const res = await (await route.fetch()).json();
    const example = res.templates.find(
      (t: { id: string }) => t.id === "bambu-a1",
    );
    const copy = {
      ...example,
      id: "my-a1",
      definition: { ...example.definition, name: "工作室 A1" },
      builtin: false,
    };
    const retired = {
      ...example,
      id: "prior-a1",
      definition: { ...example.definition, name: "原始规格" },
      retired: true,
      replacement: "bambu-a1",
    };
    await route.fulfill({
      json: {
        ...res,
        demo: false,
        studioDiscovery: studio,
        windows: false,
        devices: pinned
          ? [
              {
                id: "bound",
                name: "已添加的 A1",
                templateId: "prior-a1",
                host: a1.host,
                model: "A1",
                enabled: false,
                online: false,
                serial: a1.serial,
                pinned: false,
              },
            ]
          : [],
        templates: [
          ...res.templates,
          copy,
          retired,
          { id: "my-meter", builtin: false, definition: diy },
        ],
        templateUpdates: catalog,
      },
    });
  });
  await page.route("**/manage/discover", async (route) => {
    checks.push(route.request().postDataJSON());
    return route.fulfill({ json: { ...result, studio } });
  });
  await page.route("**/manage/template-updates", async (route) => {
    const body = route.request().postDataJSON();
    changes.push(body);
    if (body.action === "subscribe") {
      if (fail)
        return route.fulfill({
          status: 400,
          json: { detail: "模板库清单格式有误" },
        });
      catalog = {
        ...catalog,
        sources: [
          {
            id: "studio-1",
            name: body.name,
            url: body.url,
            peer: body.peer,
            count: 3,
            revision: 2,
            checking: false,
            error: "",
          },
        ],
      };
    } else if (body.action === "remove") {
      catalog = { ...catalog, sources: [] };
    } else if (body.action === "publish") {
      catalog = { ...catalog, published: body.ids };
    } else
      catalog =
        "automatic" in body
          ? { ...catalog, automatic: body.automatic }
          : {
              ...catalog,
              checked: 1797100000,
              revision: fail ? catalog.revision : catalog.revision + 1,
              error: fail ? "更新失败，继续使用本地模板" : "",
            };
    return route.fulfill({ json: catalog });
  });
  page.on("request", (r) => {
    if (
      r.method() === "POST" &&
      /\/manage\/(save|test|enable|remove)$/.test(r.url())
    )
      requests.push(r.url());
  });
  await page.goto("/#settings");
  if (pinned)
    await page.locator(".map-leaf").filter({ hasText: "已添加的 A1" }).click();
  else {
    await page.getByRole("button", { name: "添加设备", exact: true }).click();
    await expect(
      page.getByRole("region", { name: studio ? "工作室发现" : "局域网发现" }),
    ).toBeVisible();
  }
  return {
    checks,
    requests,
    changes,
    setFail: () => {
      fail = true;
    },
    result: (value: typeof result) => {
      result = value;
    },
  };
}

test("a remote hint is tested and saved with its discovery ticket and no manual host choice", async ({page}) => {
  const posts: Record<string, unknown>[] = [];
  await page.route(/\/manage\/(test|save)$/, r => {
    posts.push(r.request().postDataJSON());
    return r.fulfill({ json: r.request().url().endsWith("/test")
      ? { identity:true, mqtt:true, telemetry:true, camera:null } : { ok:true, studio:true } });
  });
  await fixture(page, false, true);
  const section = page.getByRole("region", { name: "工作室发现" });
  await section.getByText("Bambu Lab A1", {exact:true}).click();
  await expect(page.getByText("添加到工作室", {exact:true})).toBeVisible();
  await expect(section).not.toContainText(a1.host);
  await expect(page.getByLabel("IP 地址", { exact: true })).not.toBeVisible();
  await page.locator("summary").filter({ hasText:"设备详情" }).click();
  await expect(page.getByLabel("IP 地址", { exact:true })).toHaveValue(a1.host);
  await expect(page.getByLabel("IP 地址", { exact:true })).not.toBeEditable();
  await expect(page.getByLabel("序列号", { exact:true })).not.toBeEditable();
  await expect(page.getByRole("combobox", { name: "设备模板", exact:true })).toBeDisabled();
  expect(posts).toHaveLength(0);
  await page.locator("input[type=password]").fill("example1");
  await page.getByRole("button", { name: "测试连接" }).click();
  await expect(page.locator(".checks")).toContainText("通过");
  await page.getByRole("button", { name: "保存配置" }).click();
  await expect(section).toHaveCount(0);
  expect(posts).toHaveLength(2);
  for (const post of posts) {
    expect(post).toMatchObject({ discoveryToken: "e".repeat(64), host: a1.host, serial: a1.serial, code: "example1" });
    expect(post.nodeId).toBeUndefined();
    expect(post.id).toBeUndefined();
  }
});

test("a survey interruption keeps the selection, but loss of permission clears it and its code", async ({ page }) => {
  await fixture(page, false, true);
  const section = page.getByRole("region", { name: "工作室发现" });
  await section.getByText("Bambu Lab A1", { exact:true }).click();
  const code = page.locator("input[type=password]");
  await code.fill("example1");
  let status = 503;
  await page.route("**/manage/discover", r => r.fulfill({ status, json: {} }));
  await section.getByRole("button", { name:"重新查找设备" }).click();
  await expect(section).toContainText("暂时无法查找");
  await expect(code).toHaveValue("example1");
  await expect(section.getByText("Bambu Lab A1", { exact:true })).toBeVisible();
  status = 403;
  await section.getByRole("button", { name:"重新查找设备" }).click();
  await expect(section.getByText("Bambu Lab A1", { exact:true })).toHaveCount(0);
  await expect(code).toHaveValue("");
  await expect(page.getByLabel("IP 地址", { exact:true })).toHaveValue("");
  await expect(page.getByRole("button", {name:"改为手动填写"})).toHaveCount(0);
});

test("Pi onboarding handles conflicting and unidentified models without choosing a default", async ({
  page,
}) => {
  const f = await fixture(page);
  const section = page.getByRole("region", { name: "局域网发现" });
  await expect(
    section.getByText("Bambu Lab A1", { exact: true }),
  ).toBeVisible();
  const host = page.getByLabel("IP 地址", { exact: true });
  await expect(host).toHaveValue("");
  await expect(
    page
      .getByLabel("设备模板", { exact: true })
      .locator("option[value='prior-a1']"),
  ).toHaveCount(0);
  f.result({
    devices: [{ ...a1, templates: ["bambu-a1", "my-a1"] }],
    scanning: false,
    unavailable: [],
  });
  await section.getByRole("button", { name: "重新查找设备" }).click();
  await section.getByRole("button", { name: /2 个模板匹配/ }).click();
  await expect(host).toHaveValue("");
  await section.getByRole("button", { name: "工作室 A1" }).click();
  await expect(host).toHaveValue(a1.host);
  await expect(page.getByLabel("设备名称", { exact: true })).toHaveValue(
    "工作室 A1",
  );
  await expect(page.getByLabel("序列号", { exact: true })).toHaveValue(
    a1.serial,
  );
  f.result({
    devices: [{ ...a1, model: "N9", host: "192.168.31.8", templates: [] }],
    scanning: false,
    unavailable: [],
  });
  await section.getByRole("button", { name: "重新查找设备" }).click();
  await section.getByText(/型号待确认/).click();
  await expect(section.getByText("Bambu Lab X2D")).toBeVisible();
  await expect(section.getByText("原始规格")).toHaveCount(0);
  await expect(section.getByText("室内传感器")).toHaveCount(0);
  await expect(host).toHaveValue(a1.host);
  expect(f.requests).toEqual([]);
});
test("a phone can add a matching custom mDNS device without submitting a request", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 812 });
  const f = await fixture(page);
  await page.getByRole("button", { name: /Studio Meter 1/ }).click();
  await expect(page.getByLabel("IP 地址", { exact: true })).toHaveValue(
    meter.host,
  );
  await expect(page.locator("input[type=number]").first()).toHaveValue("8009");
  await expect(page.getByLabel("只读路径")).toHaveValue("/status");
  await expect(page.locator("fieldset select").first()).toHaveValue("my-meter");
  await expect(page.locator("input[type=password]")).toHaveCount(0);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBeTruthy();
  await page
    .locator("dialog.option-sheet[open] .bar")
    .getByRole("button", { name: "关闭", exact: true })
    .click();
  await page.getByRole("button", { name: "添加设备", exact: true }).click();
  await expect(page.getByLabel("IP 地址")).toHaveValue(meter.host);
  await expect(
    page.getByRole("button", { name: /Studio Meter 1/ }),
  ).toBeVisible();
  expect(f.requests).toEqual([]);
});
test("discovery streams hints and never erases manual form data on failure", async ({
  page,
}) => {
  const f = await fixture(page);
  const find = page.getByRole("button", { name: "重新查找设备" });
  await expect(find).toBeEnabled();
  await page.getByLabel("设备名称", { exact: true }).fill("手填设备");
  f.result({ devices: [], scanning: true, unavailable: [] });
  await find.click();
  await expect(find).toBeDisabled();
  f.result({ devices: [meter], scanning: false, unavailable: ["设备广播"] });
  await expect(page.getByText(/设备广播不可用/)).toBeVisible();
  await expect(
    page.getByRole("button", { name: /Studio Meter 1/ }),
  ).toBeVisible();
  await page.route("**/manage/discover", (r) =>
    r.fulfill({ status: 503, json: {} }),
  );
  await find.click();
  await expect(page.getByText(/暂时无法查找/)).toBeVisible();
  await expect(page.getByLabel("设备名称", { exact: true })).toHaveValue(
    "手填设备",
  );
  await expect(
    page.getByRole("button", { name: /Studio Meter 1/ }),
  ).toHaveCount(0);
  expect(f.requests).toEqual([]);
});
test("official library updates, opt out and offline fallback keep the DIY draft", async ({
  page,
}) => {
  const f = await fixture(page);
  await page.getByRole("button", { name: "管理模板", exact: true }).click();
  const sync = page.getByRole("region", { name: "官方模板更新" });
  const auto = sync.getByRole("checkbox", { name: "每天自动更新" });
  await expect(auto).toBeChecked();
  await auto.click();
  await expect(auto).not.toBeChecked();
  await expect(sync.getByText("v1", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "新建模板" }).click();
  await page.getByLabel("模板名称").fill("DIY");
  await page.getByRole("switch", { name: "自动发现设备" }).click();
  await page.getByLabel("名称前缀").fill("MySensor");
  const check = sync.getByRole("button", { name: "检查更新" });
  await check.click();
  await expect(sync.getByText("v2", { exact: true })).toBeVisible();
  await expect(page.getByLabel("名称前缀")).toHaveValue("MySensor");
  await expect(page.getByLabel("模板名称")).toHaveValue("DIY");
  f.setFail();
  await check.click();
  await expect(sync.getByRole("alert")).toBeVisible();
  await expect(sync.getByText("v2", { exact: true })).toBeVisible();
  await expect(page.getByLabel("名称前缀")).toHaveValue("MySensor");
});
test("a locked printer keeps its original binding until the administrator saves the new definition", async ({
  page,
}) => {
  const f = await fixture(page, true);
  const select = page.locator("fieldset select").first();
  await expect(select).toHaveValue("prior-a1");
  await expect(page.getByText("已锁定原模板")).toBeVisible();
  await page.getByText(/查看新版变化/).click();
  await expect(page.getByText(/原始规格 → Bambu Lab A1/)).toBeVisible();
  await page.getByRole("button", { name: "选用新版" }).click();
  await expect(page.getByText("已选新版，待保存")).toBeVisible();
  await page.getByRole("button", { name: "保留原版" }).click();
  await expect(select).toHaveValue("prior-a1");
  await page.getByRole("button", { name: "选用新版" }).click();
  await expect(select).toHaveValue("bambu-a1");
  await expect(page.getByLabel("IP 地址", { exact: true })).toHaveValue(
    a1.host,
  );
  await expect(page.locator("input[type=password]")).toHaveValue("");
  expect(f.requests).toEqual([]);
  await page.route("**/manage/save", async (r) => {
    const data = r.request().postDataJSON();
    expect(data.id).toBe("bound");
    expect(data.templateId).toBe("bambu-a1");
    return r.fulfill({ json: { id: "bound", ok: true } });
  });
  await page.getByRole("button", { name: "保存配置" }).click();
  await expect.poll(() => f.requests.length).toBe(1);
});
test("studio libraries on small screens can use a peer, a URL, and a failed fetch preserves the form", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 812 });
  const f = await fixture(page);
  await page.getByRole("button", { name: "管理模板", exact: true }).click();
  await page.getByRole("button", { name: /管理订阅/ }).click();
  const dialog = page.getByRole("dialog", { name: "管理订阅" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "订阅", exact: true }).click();
  await expect(dialog.getByText("已订阅，模板已加入列表")).toBeVisible();
  expect(f.changes[0]).toMatchObject({
    action: "subscribe",
    peer: "node-A",
    name: "北区工坊",
  });
  expect(f.changes[0]).not.toHaveProperty("url");
  page.once("dialog", (d) => d.accept());
  await dialog.getByRole("button", { name: "取消订阅 北区工坊" }).click();
  await expect(dialog.getByText("已取消订阅")).toBeVisible();
  await dialog.getByRole("button", { name: "HTTPS 链接" }).click();
  const link = dialog.getByLabel("模板库链接");
  const url = "https://example.org/studio/list.json";
  await link.fill(url);
  await dialog.getByLabel("模板库名称").fill("测试工作室");
  f.setFail();
  await dialog.getByRole("button", { name: "订阅", exact: true }).click();
  await expect(dialog.getByRole("alert")).toContainText("模板库清单格式有误");
  await expect(link).toHaveValue(url);
  expect(f.changes[2]).toMatchObject({
    action: "subscribe",
    url,
    name: "测试工作室",
  });
  expect(f.changes[2]).not.toHaveProperty("peer");
  expect(
    await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
  ).toBeTruthy();
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  expect(f.requests).toEqual([]);
});
test("sharing exports only selected definitions and publication requires a separate confirmation", async ({
  page,
}) => {
  const f = await fixture(page);
  await page.getByRole("button", { name: "管理模板", exact: true }).click();
  await page.getByRole("button", { name: "分享模板" }).click();
  const dialog = page.getByRole("dialog", { name: "分享模板" });
  const publish = dialog.getByRole("button", { name: "发布所选模板" });
  await expect(publish).toBeDisabled();
  await dialog.getByLabel("室内传感器").check();
  const event = page.waitForEvent("download");
  await dialog.getByRole("button", { name: "导出模板库" }).click();
  const dl = await event;
  const result = JSON.parse(
    (await import("node:fs")).readFileSync(await dl.path(), "utf8"),
  );
  expect(Object.values(result.templates)).toEqual([diy]);
  expect(result.revision).toBeGreaterThan(0);
  expect(f.changes).toEqual([]);
  page.once("dialog", (d) => d.dismiss());
  await publish.click();
  expect(f.changes).toEqual([]);
  page.once("dialog", (d) => d.accept());
  await publish.click();
  await expect(dialog.getByText("已发布所选模板")).toBeVisible();
  expect(f.changes[0]).toMatchObject({ action: "publish", ids: ["my-meter"] });
  expect(f.requests).toEqual([]);
});

test("legacy CA enrollment requires confirmation before retry", async ({
  page,
}) => {
  await fixture(page);
  const pin = "ab".repeat(32);
  let attempts = 0;
  await page.route("**/manage/test", async (route) => {
    attempts++;
    const body = route.request().postDataJSON();
    if (body.certificate_sha256 === pin)
      return route.fulfill({
        json: { identity: true, mqtt: true, telemetry: true, camera: null },
      });
    return route.fulfill({
      status: 409,
      json: { certificateCandidate: pin, detail: "核对序列号" },
    });
  });
  await page
    .getByRole("region", { name: "局域网发现" })
    .getByText("Bambu Lab A1", { exact: true })
    .click();
  await page.locator("input[type=password]").fill("example1");
  await page.getByRole("button", { name: "测试连接" }).click();
  const confirm = page.getByRole("button", { name: "序列号一致，测试连接" });
  await expect(confirm).toBeVisible();
  expect(attempts).toBe(1);
  await page.getByLabel("IP 地址", { exact: true }).fill("192.168.31.17");
  await expect(confirm).toHaveCount(0);
  await page.getByRole("button", { name: "测试连接" }).click();
  await confirm.click();
  await expect(page.locator(".checks")).toContainText("通过");
  expect(attempts).toBe(3);
  await page.getByLabel("IP 地址", { exact: true }).fill(a1.host);
  await page.getByRole("button", { name: "测试连接" }).click();
  await expect(confirm).toBeVisible();
});
