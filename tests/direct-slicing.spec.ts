import { createHash } from "node:crypto";
import { test, expect, type Page } from "@playwright/test";

// Settings refreshes the node list after changing an option.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const node = "b".repeat(32),
  workerName = "设计工作站",
  remote = "@" + node + ":a1";
const provider = {
  id: "bambu-studio",
  name: "Bambu Studio",
  version: "1.0.0",
  capability: "slice",
  busy: false,
  presets: [{ model: "A1", diameter: "0.4", quality: "0.20mm Standard" }],
};
const worker = {
  ...provider,
  node,
  name: workerName,
  engine: provider.name,
  transport: "lan",
  provider: provider.id,
};
const stl = {
  name: "试件.stl",
  mimeType: "model/stl",
  buffer: Buffer.from("solid demo\nendsolid demo"),
};
const output = Buffer.from("mock G-Code 3MF");
const hash = (data: Buffer) => createHash("sha256").update(data).digest("hex");
const result = {
  sha256: hash(output),
  size: output.length,
  plate: 1,
  seconds: 210,
  grams: 2,
};
const api = "/manage/mesh/peer/" + node + "/manage/slicing/jobs/";
const jobUrl = "**" + api + "**";
async function fixture(page: Page, location = "a1") {
  await page.addInitScript(() =>
    Object.assign(window, { EventSource: class {} }),
  );
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: true } }),
  );
  await page.route("**/api/v1/devices/*/live", (r) => r.abort());
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    const connections = [
      { id: "a1", host: "工作室 Pi", online: true, local: true, waiting: 0 },
      { id: remote, host: workerName, online: true, local: false, waiting: 1 },
    ];
    const a = {
      ...data.devices.find((d: { id: string }) => d.id === "a1"),
      canReprint: true,
      online: true,
      state: "FINISH",
      printQueue: { revision: 0, items: [] },
      name: "A1",
      connections,
    };
    data.devices = [
      a,
      {
        ...a,
        id: remote,
        alternateOf: a.id,
        meshNode: node,
        nodeId: node,
        meshOnline: true,
        meshHost: workerName,
        name: "A1 · " + workerName,
        nativeName: "A1",
        printQueue: {
          revision: 3,
          items: [
            {
              id: 17,
              plate: 1,
              record: 4,
              task: "工作站独立任务",
              seconds: 500,
            },
          ],
        },
      },
    ];
    data.demo = false;
    await r.fulfill({ json: data });
  });
  await page.goto("/#" + location);
  await expect(page.locator("main h1")).toBeVisible();
}
async function open(page: Page, workers = [worker]) {
  await page.route("**/manage/slicing", (r) => r.fulfill({ json: workers }));
  await fixture(page);
  await page.getByRole("button", { name: "新建任务" }).click();
  await expect(page.getByRole("group", { name: "任务文件来源" })).toHaveCount(
    0,
  );
}
test("a duplicated printer defaults to this host and switches queues without mutating either", async ({
  page,
}) => {
  const writes: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST") writes.push(r.url());
  });
  await fixture(page);
  const routes = page.getByRole("group", { name: "打印机连接" });
  await expect(routes).toBeHidden();
  await page.locator("summary").filter({hasText: "切换队列"}).click();
  const here = routes.getByRole("button", { name: /工作室 Pi/ }),
    other = routes.getByRole("button", { name: /设计工作站/ });
  await expect(here).toHaveAttribute("aria-pressed", "true");
  await expect(
    page.locator("#navigation").getByText("A1", { exact: true }),
  ).toHaveCount(1);
  await expect(page.getByText("工作站独立任务")).toHaveCount(0);
  await other.click();
  await expect(page.locator("main h1")).toHaveText("A1");
  await page.locator("summary").filter({hasText: "切换队列"}).click();
  await expect(other).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByText("工作站独立任务")).toBeVisible();
  await here.click();
  await expect(page.locator("main h1")).toHaveText("A1");
  await expect(page.getByText("工作站独立任务")).toHaveCount(0);
  expect(writes).toEqual([]);
});

test("changing hosts preserves the selected category and its return link", async ({
  page,
}) => {
  await fixture(page, "type/3d/a1");
  const routes = page.getByRole("group", { name: "打印机连接" });
  await expect(routes).toBeHidden();
  await page.locator("summary").filter({hasText: "切换队列"}).click();
  await routes.getByRole("button", { name: /设计工作站/ }).click();
  await expect(page.locator("main h1")).toHaveText("A1");
  expect(decodeURIComponent(new URL(page.url()).hash)).toBe(
    "#type/3d/" + remote,
  );
  await page.locator("summary").filter({hasText: "切换队列"}).click();
  await routes.getByRole("button", { name: /工作室 Pi/ }).click();
  await expect(page.locator("main h1")).toHaveText("A1");
  await page.getByRole("button", { name: "返回3D 打印机总览" }).click();
  await expect(page).toHaveURL(/#type\/3d$/);
});

test("topology works without Tailscale and plugin settings stay on the local node", async ({
  page,
}) => {
  const changes: unknown[] = [];
  let enabled = false;
  const sharing = {
    name: "工作室 Pi",
    enabled: true,
    key: "a".repeat(64),
    ready: true,
    lan: true,
    lanEnabled: true,
    paused: false,
    tailscale: false,
    mismatch: false,
    peers: [
      {
        id: "localpc",
        node,
        approved: true,
        key: "b".repeat(64),
        online: true,
        name: workerName,
        connected: true,
        transport: "lan",
        capabilities: [provider],
        devices: [
          { id: "a1", name: "A1", kind: "3d", online: true, alsoLocal: "a1" },
        ],
      },
    ],
  };
  await page.route("**/manage/mesh", (r) => {
    if (r.request().method() === "POST") {
      changes.push(r.request().postDataJSON());
      sharing.paused = true;
      sharing.lanEnabled = false;
    }
    return r.fulfill({ json: sharing });
  });
  // Keep the demo overview as the local device source even while another
  // worker is adding a photo printer to the shared demo server.
  await page.route("**/manage/devices", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), demo: true, devices: [] },
    });
  });
  await page.route("**/manage/nodes", async (r) => {
    const [own] = await (await r.fetch()).json();
    return r.fulfill({
      json: [
        {
          ...own,
          name: sharing.name,
          sharing,
          plugins: [
            { ...provider, installed: enabled, available: enabled, enabled },
          ],
        },
      ],
    });
  });
  await page.route("**/manage/plugins", (r) => {
    changes.push(r.request().postDataJSON());
    enabled = true;
    return r.fulfill({ json: [provider] });
  });
  await fixture(page, "settings");
  const map = page.locator(".map-host");
  await expect(map.filter({ hasText: workerName })).toContainText("局域网直连");
  await expect(map.filter({ hasText: workerName })).toContainText("切片");
  await expect(page.locator("svg [data-from].vpn")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "A1 · 工作室 Pi · 2 / 2 条连接在线" })).toBeVisible();
  await map.filter({ hasText: sharing.name }).click();
  const local = page.getByRole("region", { name: "主机插件" });
  await local.getByRole("button", { name: "启用插件" }).click();
  await expect(local).toContainText("可供工作室使用");
  await page.getByRole("button", { name: /暂停连接/ }).click();
  await expect(
    page.getByRole("button", { name: /暂停连接/ }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(changes).toEqual([
    { id: provider.id, action: "enable" },
    { action: "pause" },
  ]);
});
test("a dropped response resumes by id, verifies the result and stages it on the local printer only", async ({
  page,
}) => {
  const requests: string[] = [];
  const unsafe: string[] = [];
  let url = "",
    getCount = 0;
  page.on("request", (r) => {
    if (r.method() === "POST" && /reprint\/(start|queue|bed)/.test(r.url()))
      unsafe.push(r.url());
  });
  await page.route(jobUrl, (r) => {
    const req = r.request(),
      u = new URL(req.url());
    const id = u.pathname.slice(api.length).split("/")[0];
    if (u.pathname.endsWith("/cancel"))
      return r.fulfill({ json: { ok: true } });
    if (u.pathname.endsWith("/download")) return r.fulfill({ body: output });
    if (req.method() === "POST") {
      expect(req.postDataBuffer()).toEqual(stl.buffer);
      expect(Object.fromEntries(u.searchParams)).toEqual({
        provider: worker.provider,
        model: "A1",
        format: "stl",
        plate: "1",
        diameter: "0.4",
        bed: "smooth",
        color: "00AE42",
      });
      requests.push("submit");
      url = u.pathname;
      return r.fulfill({
        json: { id, phase: "slicing", inputSha256: hash(stl.buffer) },
      });
    }
    expect(u.pathname).toBe(url);
    if (!getCount++) return r.abort();
    return r.fulfill({
      json: { id, phase: "ready", inputSha256: hash(stl.buffer), result },
    });
  });
  await page.route("**/manage/jobs/upload?*", (r) => {
    expect(new URL(r.request().url()).pathname).toBe("/manage/jobs/upload");
    expect(r.request().postDataBuffer()).toEqual(output);
    requests.push("stage");
    return r.fulfill({
      json: {
        upload: "one",
        model: "Bambu Lab A1",
        plates: [1, 2],
        sha256: result.sha256,
      },
    });
  });
  await page.route("**/manage/reprint/prepare", (r) => {
    expect(r.request().postDataJSON()).toMatchObject({
      device: "a1",
      upload: "one",
      plate: 1,
    });
    requests.push("prepare");
    return r.fulfill({
      json: {
        model: "Bambu Lab A1",
        plate: 1,
        filename: "已核实.gcode.3mf",
        bed: "光面 PEI 打印板",
        nozzles: [0.4],
        filaments: [],
        canQueue: true,
        token: "test",
        reasons: [],
      },
    });
  });
  await open(page);
  await page.getByLabel("选择 3MF 文件").setInputFiles(stl);
  await page.getByLabel("打印板", { exact: true }).selectOption("smooth");
  await page.getByRole("button", { name: "开始切片" }).click();
  await expect(
    page.getByRole("status").filter({ hasText: /正在切片/ }),
  ).toBeVisible();
  await expect(page.getByText("正在核对切片进度")).toBeVisible();
  await expect(page.getByRole("button", { name: "重新查询" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "下载切片" })).toHaveAttribute(
    "download",
    "试件.gcode.3mf",
  );
  expect(requests).toEqual(["submit"]);
  await page.getByRole("button", { name: "查看并核对" }).click();
  await expect(page.getByText("已核实.gcode.3mf")).toBeVisible();
  expect(requests).toEqual(["submit", "stage", "prepare"]);
  expect(unsafe).toEqual([]);
});
test("busy or incompatible slice hosts and narrow screens", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await page.emulateMedia({ colorScheme: "dark" });
  await open(page, [{ ...worker, busy: true }]);
  await page.getByLabel("选择 3MF 文件").setInputFiles(stl);
  await expect(page.getByText(/切片服务繁忙/)).toBeVisible();
  await expect(page.getByRole("button", { name: "开始切片" })).toBeDisabled();
  expect(
    await page
      .locator(".slicing")
      .evaluate((el) => el.scrollWidth - el.clientWidth),
  ).toBeLessThan(2);
  await page.route("**/manage/slicing", (r) =>
    r.fulfill({
      json: [{ ...worker, presets: [{ ...worker.presets[0], model: "X2D" }] }],
    }),
  );
  await page.locator(".slicing summary").filter({hasText:"高级设置"}).click();
  await page.getByRole("button", { name: "重新查找" }).click();
  await expect(page.getByText("暂时无法为 A1 切片")).toBeVisible();
});
test("3MF uses a chosen plate and its original settings, cancellation is scoped to the same job", async ({
  page,
}) => {
  const model = { ...stl, name: "原工程.3mf" };
  let submit = "",
    cancel = "";
  await page.route(jobUrl, (r) => {
    const u = new URL(r.request().url()),
      id = u.pathname.slice(api.length).split("/")[0];
    if (u.pathname.endsWith("/cancel")) {
      cancel = u.pathname;
      return r.fulfill({ json: { ok: true } });
    }
    if (r.request().method() === "POST") {
      submit = u.pathname;
      expect(Object.fromEntries(u.searchParams)).toEqual({
        format: "3mf",
        model: "A1",
        provider: "bambu-studio",
        plate: "3",
      });
    }
    return r.fulfill({
      json: { id, phase: "slicing", inputSha256: hash(model.buffer) },
    });
  });
  await open(page);
  await page.route("**/manage/jobs/upload?*", (r) =>
    r.fulfill({
      json: { project: true, model: "Bambu Lab A1", plates: [1, 3] },
    }),
  );
  await page.getByLabel("选择 3MF 文件").setInputFiles(model);
  await expect(page.getByLabel("喷嘴直径")).toHaveCount(0);
  await page.getByLabel("打印盘", { exact: true }).fill("3");
  await page.getByRole("button", { name: "开始切片" }).click();
  await expect(page.getByLabel("选择 3MF 文件")).toHaveCount(0);
  await page.getByRole("button", { name: "取消切片" }).click();
  await expect.poll(() => cancel).toBe(submit + "/cancel");
  await expect(page.getByLabel("选择 3MF 文件")).toBeEnabled();
});

for (const http of [false, true]) {
  test(
    "a result digest mismatch cannot download or stage a file " +
      (http ? "over LAN HTTP" : "with Web Crypto"),
    async ({ page }) => {
      if (http) {
        await page.addInitScript(() =>
          Object.defineProperty(crypto, "subtle", { value: undefined }),
        );
      }
      let staged = false;
      await page.route("**/manage/jobs/upload?*", (r) => {
        staged = true;
        return r.abort();
      });
      await page.route(jobUrl, (r) => {
        const u = new URL(r.request().url());
        if (u.pathname.endsWith("/cancel"))
          return r.fulfill({ json: { ok: true } });
        if (u.pathname.endsWith("/download"))
          return r.fulfill({ body: Buffer.alloc(output.length, 0) });
        return r.fulfill({
          json: {
            id: u.pathname.slice(api.length),
            phase: "ready",
            inputSha256: hash(stl.buffer),
            result,
          },
        });
      });
      await open(page);
      await page.getByLabel("选择 3MF 文件").setInputFiles(stl);
      await page.getByRole("button", { name: "开始切片" }).click();
      await expect(page.getByRole("alert")).toContainText("校验不一致");
      await expect(page.getByRole("link", { name: "下载切片" })).toHaveCount(0);
      await expect(
        page.getByRole("button", { name: "查看并核对" }),
      ).toHaveCount(0);
      expect(staged).toBe(false);
    },
  );
}

test("an unsliced 3MF can be explicitly saved with no worker and no queue writes", async ({
  page,
}) => {
  const posts: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST") posts.push(new URL(r.url()).pathname);
  });
  await page.route("**/manage/jobs/upload?*", (r) =>
    r.fulfill({ json: { project: true, model: "Bambu Lab A1", plates: [2] } }),
  );
  await page.route("**/manage/files/projects", (r) =>
    r.fulfill({ json: { added: true } }),
  );
  await open(page, []);
  await page
    .getByLabel("选择 3MF 文件")
    .setInputFiles({ ...stl, name: "把手.3mf" });
  await expect(page.getByText("暂时无法为 A1 切片")).toBeVisible();
  expect(posts).toEqual(["/manage/jobs/upload"]);
  await page.getByRole("button", { name: "保存到文件库" }).click();
  await expect(page.getByText("已保存到文件库")).toBeVisible();
  await expect(
    page.getByRole("button", { name: "完成", exact: true }),
  ).toBeVisible();
  expect(posts).toEqual(["/manage/jobs/upload", "/manage/files/projects"]);
});
test("automatic routing shows progress and retries on one persistent task without printing", async ({
  page,
}) => {
  const jobs = new Set<string>();
  const starts: string[] = [];
  let reads = 0;
  page.on("request", (req) => {
    if (req.method() === "POST" && /reprint\/(start|queue|bed)/.test(req.url()))
      starts.push(req.url());
  });
  await page.route("**/manage/compute/jobs/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const id = path.split("/")[4];
    jobs.add(id);
    if (path.endsWith("/cancel")) return route.fulfill({ json: { ok: true } });
    if (path.endsWith("/download")) return route.fulfill({ body: output });
    const info = { id, inputSha256: hash(stl.buffer), worker: workerName };
    if (req.method() === "POST") {
      expect(req.postDataBuffer()).toEqual(stl.buffer);
      return route.fulfill({
        json: { ...info, phase: "waiting", attempts: 0 },
      });
    }
    if (!reads++)
      return route.fulfill({
        json: { ...info, phase: "reconnecting", progress: 30, attempts: 1 },
      });
    return route.fulfill({
      json: { ...info, phase: "ready", result, attempts: 2 },
    });
  });
  await page.route("**/manage/slicing", (r) =>
    r.fulfill({
      json: [
        {
          ...worker,
          compute: { version: 1, cores: 10, cpu: 7, memory: 8192, free: 3072 },
        },
      ],
    }),
  );
  await fixture(page);
  await page.getByRole("button", { name: "新建任务" }).click();
  await page.getByLabel("选择 3MF 文件").setInputFiles(stl);
  const pick = page.getByLabel("切片主机", { exact: true });
  await expect(pick).toHaveValue("auto");
  await expect(pick).toBeHidden();
  await page.locator(".slicing summary").filter({hasText:"高级设置"}).click();
  await pick.selectOption(node + "/bambu-studio");
  await expect(pick).toHaveValue(node + "/bambu-studio");
  await pick.selectOption("auto");
  await page.getByRole("button", { name: "开始切片" }).click();
  await expect(page.getByText("等待切片")).toBeVisible();
  await expect(page.getByText("正在核对切片进度")).toBeVisible();
  await expect(
    page.getByRole("progressbar", { name: "切片阶段进度" }),
  ).toHaveAttribute("value", "30");
  await expect(page.getByRole("link", { name: "下载切片" })).toBeVisible();
  const details = page.locator(".slicing details").filter({hasText: "执行详情"});
  await expect(details).not.toHaveAttribute("open", "");
  await details.locator("summary").click();
  await expect(details).toContainText(/设计工作站 · 第 2 次/);
  expect(jobs.size).toBe(1);
  expect(starts).toEqual([]);
});
for (const lost of ["502", "truncated"]) {
  test("a lost compute submission is reconciled on the original ID without another upload · " + lost, async ({ page }) => {
    const calls: string[] = [];
    const writes: string[] = [];
    let submitted = "";
    page.on("request", req => {
      if (req.method() === "POST" && /\/(?:reprint|slicing\/jobs|jobs\/upload)/.test(req.url())) writes.push(req.url());
    });
    await page.route("**/manage/slicing", r => r.fulfill({
      json: [{ ...worker, compute: { version: 1, cores: 10, cpu: 7, memory: 8192, free: 3072 } }],
    }));
    await page.route("**/manage/compute/jobs/**", r => {
      const req = r.request();
      const path = new URL(req.url()).pathname;
      const id = path.split("/")[4];
      if (path.endsWith("/cancel")) return r.fulfill({json:{ok:true}});
      if (path.endsWith("/download")) {
        calls.push("download " + id);
        return r.fulfill({body:output});
      }
      calls.push(req.method() + " " + id);
      if (req.method() === "POST") {
        submitted = id;
        expect(req.postDataBuffer()).toEqual(stl.buffer);
        return lost === "502"
          ? r.fulfill({status:502,body:"private-host failed to reply"})
          : r.fulfill({contentType:"application/json",body:'{"id":"'});
      }
      return r.fulfill({ json: {
        id, inputSha256:hash(stl.buffer), worker:workerName,
        phase:"ready", attempts:1, result,
      } });
    });
    await fixture(page);
    await page.getByRole("button",{name:"新建任务"}).click();
    await page.getByLabel("选择 3MF 文件").setInputFiles(stl);
    await page.getByRole("button",{name:"开始切片"}).click();
    await expect(page.getByRole("link",{name:"下载切片"})).toBeVisible();
    await expect(page.locator(".slicing")).not.toContainText(/private-host|502|重新查询/);
    expect(submitted).toBeTruthy();
    expect(calls).toEqual(["POST " + submitted,"GET " + submitted,"download " + submitted]);
    expect(writes).toEqual([]);
  });
}
