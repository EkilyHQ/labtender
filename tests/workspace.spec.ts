import { expect, test, type Page } from "@playwright/test";
import { mac, pi, pc, notebook, studioFixture } from "./studio-fixture";

const group = "1a79cbb5edbb" + "0".repeat(52),
  version = "4".repeat(64);
const local = { node: mac, name: "Mac", fingerprint: "24AE61C01D08617055C2" };
const first = {
  node: pi,
  name: "树莓派 3",
  fingerprint: "18633C6B6514340FC71A",
};
const desk = { node: pc, name: "小娜", fingerprint: "483E126E3A275EC67587" };
const laptop = {
  node: notebook,
  name: "ThinkPad",
  fingerprint: "DCED99A7702019433C96",
};
const candidate = {
  node: "e".repeat(32),
  name: "Ubuntu",
  fingerprint: "2568E4B13C0283D8351A",
  code: "LT1.example",
};
const fixture = {
  local,
  group,
  version,
  members: [local, first, desk, laptop],
  candidates: [candidate],
};
const dir = "artifacts/local-qa/member19/";
const capture = process.env.MEMBER_GALLERY;
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});
async function open(
  page: Page,
  start: object,
  previous = false,
  enabled = true,
) {
  if (previous)
    await page.route("**/*", async (r) => {
      const path = new URL(r.request().url()).pathname;
      if (
        path === "/" ||
        (path.startsWith("/assets/") && !path.includes(".."))
      ) {
        return r.fulfill({
          path: dir + "before" + (path === "/" ? "/index.html" : path),
        });
      }
      return r.fallback();
    });
  const { map } = await studioFixture(page, { automatic: true });
  // Membership changes cause immediate back-to-back host refreshes. Reuse
  // the same fixture so aborting one never races a second upstream fetch.
  const nodes = await page.evaluate(async () =>
    (await fetch("/manage/nodes")).json(),
  );
  await page.route("**/manage/nodes", (route) =>
    route.fulfill({ json: nodes }),
  );
  const panel = page.locator(".mesh").first();
  const current = { scope: start };
  const invalid = "workspaceInvalid" in start;
  const requests: Record<string, string>[] = [];
  let paused = false;
  let overlayOnly = false;
  const network: Record<string, unknown>[] = [];
  await page.route("**/manage/mesh", (r) => {
    if (r.request().method() === "POST") {
      const request = r.request().postDataJSON();
      network.push(request);
      paused = request.action === "pause";
      overlayOnly =
        request.action === "overlayOnly" || request.action === "enableOverlay";
      enabled = true;
    }
    return r.fulfill({
      json: {
        key: "3".repeat(64),
        ready: true,
        enabled,
        lan: true,
        paused,
        lanEnabled: enabled && !overlayOnly && !paused,
        canOverlayOnly: !("readOnly" in current.scope),
        overlayOnly,
        name: "Mac",
        tailscaleProxy: "Surge",
        mismatch: invalid,
        workspaceInvalid: invalid,
        workspace: enabled
          ? {
              ...current.scope,
              ...("members" in current.scope &&
              Array.isArray(current.scope.members)
                ? {
                    members: current.scope.members.map((m) => ({
                      ...m,
                      online: !paused && !(overlayOnly && m.node === pc),
                      via: m.node === notebook ? pi : undefined,
                      transport: overlayOnly ? "tailscale" : "lan",
                    })),
                  }
                : {}),
            }
          : undefined,
        peers: [
          {
            ...first,
            id: "pi",
            key: "a".repeat(64),
            member: !!("group" in current.scope),
            connected: true,
            online: true,
            approved: true,
            transport: "lan",
          },
        ],
      },
    });
  });
  await page.route("**/manage/workspace", async (r) => {
    const data = r.request().postDataJSON();
    requests.push(data);
    expect(r.request().headers()["x-labtender"]).toBe("manage");
    expect(r.request().method()).toBe("POST");
    if (data.action === "create")
      current.scope = { ...fixture, members: [local] };
    if (data.action === "invite") {
      current.scope = {
        ...fixture,
        members: [local, candidate],
        version: "2".repeat(64),
      };
      return r.fulfill({ json: { ticket: "LTW1.encrypted" } });
    }
    if (data.action === "remove")
      current.scope = {
        ...fixture,
        members: [local, first, desk],
        version: "3".repeat(64),
      };
    if (data.action === "inspect") return r.fulfill({ json: candidate });
    if (data.action === "preview") {
      if (data.code !== "LTW1.my-invite")
        return r.fulfill({ status: 400, json: { detail: "邀请无效或过期" } });
      return r.fulfill({
        json: { group, version, by: first, members: [local, first] },
      });
    }
    if (data.action === "join")
      current.scope = { ...fixture, members: [local, first] };
    return r.fulfill({ json: { ok: true } });
  });
  await map.locator(".tail-status").click();
  if (invalid) {
    await expect(panel.getByRole("alert")).toContainText("成员记录校验失败");
  } else if (enabled) {
    await expect(
      panel.getByText(previous ? "局域网直连" : "工作室连接", { exact: true }).first(),
    ).toBeVisible();
  } else {
    await expect(panel.getByRole("button", { name: "开启发现" })).toBeVisible();
  }
  if (!previous && enabled && !invalid)
    await expect(panel.getByText("工作室成员", { exact: true })).toBeVisible();
  return {
    panel,
    current,
    requests,
    network,
    dialog: panel.locator("dialog[open]"),
  };
}
test("create, invite a selected host, show a recipient-bound code", async ({
  page,
}) => {
  const { panel, dialog, requests } = await open(page, {
    local,
    code: "LT1.self",
  });
  await panel.getByText("创建工作室", { exact: true }).click();
  await expect(dialog.getByRole("checkbox", { name: /共享设备与工作室数据/ })).toBeChecked();
  await expect(dialog).toContainText("已迁入的数据仍留在工作室");
  await dialog.getByText("确认创建").click();
  await panel.getByText("邀请主机", { exact: true }).click();
  if (capture) await dialog.screenshot({ path: dir + "choose.png" });
  await dialog.getByText("Ubuntu").click();
  await expect(dialog).toContainText("2568 E4B1 3C02 83D8 351A");
  await dialog.getByText("确认邀请", { exact: true }).last().click();
  await expect(dialog.locator("textarea")).toHaveValue("LTW1.encrypted");
  expect(requests).toEqual([
    { action: "create", fingerprint: local.fingerprint, share: "devices-tasks-and-studio-data/v1" },
    {
      action: "invite",
      group,
      version,
      code: "LT1.example",
      fingerprint: candidate.fingerprint,
    },
  ]);
});
test("join from another network, reject a bad invite, require explicit review", async ({
  page,
}) => {
  const { panel, dialog, requests } = await open(page, {
    local,
    code: "LT1.self",
  });
  await panel.getByText("加入工作室", { exact: true }).click();
  if (capture) await dialog.screenshot({ path: dir + "join.png" });
  await expect(dialog.getByLabel("本机身份码")).toHaveValue("LT1.self");
  const input = dialog.locator("textarea:not([readonly])");
  await input.fill("bad");
  await dialog.getByText("核对邀请").click();
  await expect(dialog.getByRole("alert")).toContainText("邀请无效");
  await input.fill("LTW1.my-invite");
  await dialog.getByText("核对邀请").click();
  await expect(dialog).toContainText("1A79 CBB5 EDBB");
  expect(requests.map((x) => x.action)).toEqual(["preview", "preview"]);
  await expect(dialog.getByRole("checkbox", { name: /共享设备与工作室数据/ })).toBeChecked();
  await dialog.getByRole("button", { name: "确认加入" }).click();
  await expect(panel).toContainText("2 台");
  expect(requests.at(-1)).toEqual({
    action: "join",
    share: "devices-tasks-and-studio-data/v1",
    group,
    version,
    code: "LTW1.my-invite",
  });
});
test("member removal is explicit, including on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { panel, dialog, requests } = await open(page, fixture);
  await expect(panel.locator(".membership .person")).toHaveCount(4);
  await expect(panel).toContainText("经 树莓派 3 中转");
  expect(await panel.evaluate((e) => e.scrollWidth <= e.clientWidth)).toBe(
    true,
  );
  await panel.getByRole("button", { name: "管理 ThinkPad" }).click();
  await dialog.getByText("移出工作室", { exact: true }).click();
  if (capture) await dialog.screenshot({ path: dir + "remove.png" });
  await expect(dialog).toContainText("离线成员重连后同步");
  await expect(dialog).toContainText("已迁入的任务、文件和历史仍留在工作室");
  expect(requests).toEqual([]);
  await dialog.getByText("确认移出").click();
  await expect(panel).toContainText("3 台");
  expect(requests).toEqual([
    {
      action: "remove",
      node: notebook,
      group,
      version,
      fingerprint: laptop.fingerprint,
    },
  ]);
});
test("stale roster cannot authorize a removal", async ({ page }) => {
  const { panel, dialog, current, requests } = await open(page, fixture);
  await panel.getByRole("button", { name: "管理 ThinkPad" }).click();
  await dialog.getByText("移出工作室", { exact: true }).click();
  current.scope = { ...fixture, version: "9".repeat(64) };
  await expect(dialog.getByText("确认移出")).toBeDisabled({ timeout: 7500 });
  expect(requests).toEqual([]);
});
test("invite a discovered ThinkPad in place and verify its identity before granting", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 1050 });
  const { panel, dialog, requests } = await open(page, {
    ...fixture,
    members: [local, first, desk],
    candidates: [{ ...laptop, code: "LT1.thinkpad" }],
  });
  const row = panel.locator(".peer").filter({ hasText: "ThinkPad" });
  await expect(row.getByRole("button", { name: "邀请加入" })).toBeVisible();
  expect(
    await panel.evaluate((el) => el.scrollWidth - el.clientWidth),
  ).toBeLessThanOrEqual(1);
  if (capture) await panel.screenshot({ path: dir + "invite-row.png" });
  await row.getByRole("button", { name: "邀请加入" }).click();
  await expect(dialog).toContainText("DCED 99A7 7020 1943 3C96");
  expect(requests).toEqual([]);
  await dialog.getByRole("button", { name: "确认邀请" }).click();
  expect(requests).toEqual([
    {
      action: "invite",
      group,
      version,
      code: "LT1.thinkpad",
      fingerprint: laptop.fingerprint,
    },
  ]);
});

test("read-only LAN management, revoked identity and no grants from stale UI", async ({
  page,
}) => {
  const { panel, current, requests } = await open(page, {
    ...fixture,
    readOnly: true,
  });
  await expect(panel).toContainText("请在这台主机上操作");
  await expect(panel.getByRole("button", { name: "邀请主机" })).toHaveCount(0);
  await expect(
    panel.getByRole("button", { name: "管理 ThinkPad" }),
  ).toHaveCount(0);
  await expect(panel.getByRole("button", { name: "退出工作室" })).toBeDisabled();
  current.scope = { local, group, version, revoked: true, members: [first] };
  await expect(panel.getByText(/本机已被移出/)).toBeVisible({ timeout: 8000 });
  await expect(panel.getByRole("button", { name: "邀请主机" })).toHaveCount(0);
  expect(requests).toEqual([]);
});
test("pending invitation opens only on review, then needs local consent", async ({
  page,
}) => {
  const offer = {
    id: "offer-1",
    group,
    version,
    by: first,
    members: [first, local],
  };
  const { panel, dialog, requests } = await open(page, {
    local,
    code: "LT1.local",
    invitations: [offer],
  });
  await panel.getByRole("button", { name: "查看邀请" }).click();
  await expect(dialog).toContainText("来自 树莓派 3 的邀请");
  expect(requests).toEqual([]);
  await dialog.getByRole("button", { name: "确认加入" }).click();
  expect(requests).toEqual([{ action: "join", group, version, id: offer.id, share: "devices-tasks-and-studio-data/v1" }]);
});

test("start in Tailscale-only mode on an untrusted LAN", async ({ page }) => {
  const { panel, network } = await open(
    page,
    { local, code: "LT1.self" },
    false,
    false,
  );
  await panel.getByRole("button", { name: "仅用 Tailscale 开启" }).click();
  await expect(
    panel.getByRole("button", { name: /自动选择/ }),
  ).toHaveAttribute("aria-pressed", "false");
  await expect(panel).toContainText("已停止局域网的工作室广播和直连");
  expect(network).toEqual([{ action: "enableOverlay" }]);
  await expect(panel.getByRole("button", { name: "加入工作室" })).toBeVisible();
});
test("pause preserves membership and exit requires confirmation", async ({page}) => {
  const {panel, network} = await open(page, fixture);
  await panel.getByRole("button", {name: /暂停连接/}).click();
  await expect(panel.getByText("已暂停", {exact:true})).toBeVisible();
  await expect(panel).toContainText("ThinkPad");
  if (capture) await panel.screenshot({path:dir+"paused.png"});
  await panel.getByRole("button", {name: /自动选择/}).click();
  await expect(panel.getByRole("button", {name: /自动选择/})).toHaveAttribute("aria-pressed","true");
  await panel.getByRole("button", {name: "退出工作室"}).click();
  await panel.getByRole("button", {name: "取消"}).click();
  expect(network).toEqual([{action:"pause"},{action:"lan",enabled:true}]);
});
test("an existing member can restrict connections and then opt back into LAN", async ({
  page,
}) => {
  const { panel, network } = await open(page, fixture);
  await panel.getByRole("button", { name: /^仅 Tailscale/ }).click();
  await expect(panel).toContainText("看板访问范围保持不变");
  await expect(
    panel.locator(".person").filter({ hasText: "小娜" }),
  ).toContainText("未连接");
  await expect(
    panel.locator(".person").filter({ hasText: "树莓派 3" }).first(),
  ).toContainText("自动直连 · Tailscale");
  await expect(panel.locator(".person")).not.toContainText(["局域网直连"]);
  if (capture) await panel.screenshot({ path: dir + "campus.png" });
  await panel.getByRole("button", { name: /自动选择/ }).click();
  await expect(
    panel.getByRole("button", { name: /自动选择/ }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(network).toEqual([
    { action: "overlayOnly" },
    { action: "lan", enabled: true },
  ]);
  await expect(panel).toContainText("4 台");
});
test("invalid local roster disables sharing without resetting stored identity", async ({
  page,
}) => {
  const { panel, network, requests } = await open(page, {
    workspaceInvalid: true,
  });
  await expect(panel).toContainText("共享已暂停");
  await expect(panel.getByRole("button", { name: "关闭共享" })).toBeDisabled();
  await expect(panel.getByRole("button", { name: "邀请主机" })).toHaveCount(0);
  await expect(panel.getByRole("switch")).toHaveCount(0);
  expect([...network, ...requests]).toEqual([]);
});
if (capture)
  for (const previous of [true, false])
    for (const mobile of [false, true]) {
      test("gallery " + previous + " " + mobile, async ({ page }) => {
        await page.setViewportSize(
          mobile ? { width: 390, height: 1100 } : { width: 1512, height: 1220 },
        );
        const { panel } = await open(page, fixture, previous);
        await page.evaluate(() => document.fonts.ready);
        await panel.screenshot({
          path:
            dir +
            (mobile ? "mobile-" : "") +
            (previous ? "prev" : "after") +
            ".png",
        });
      });
    }
