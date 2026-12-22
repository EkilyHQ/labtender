import { test, expect, type Page } from "@playwright/test";
const me = "a".repeat(32),
  pi = "b".repeat(32);
async function setup(page: Page, old = false, rich = false) {
  const writes: string[] = [];
  const messages: any[] = [
    {
      name: "树莓派 3",
      node: pi,
      text: "这盘已经打好了，大家看看成品。",
      card: {
        type: "device",
        node: me,
        device: "a1",
        key: "",
        label: "Bambu Lab A1",
      },
    },
    { name: "Mac", node: me, mine: true, text: "收到，我来核对下一盘的用料。" },
    {
      name: "树莓派 3",
      node: pi,
      text: "新文件已经整理到工作室目录。",
      card: {
        type: "file",
        node: "",
        device: "",
        key: "c".repeat(64),
        label: "定位板 · 第二版.3mf",
      },
    },
  ].map((m, i) => ({
    ...m,
    at: Date.now() - 60000 * (5 - i),
    seq: i + 1,
    channel: "studio",
  }));
  if (rich) {
    const card = (type: string, label: string, key = "") => ({
      type,
      label,
      key,
      node: me,
      device: "a1",
    });
    const list = [
      card(
        "task",
        "Sona06-D5-A1-12up-Re0ddb933b835-c6250445 · Bambu Lab A1 · 树莓派 3",
        "116",
      ),
      card("device", "Bambu Lab A1 · 树莓派 3"),
      card(
        "material",
        "AMS Lite 1 · 1 · PLA Basic · 黑色 · Bambu Lab A1 · 树莓派 3",
        "AMS Lite 1 · 1",
      ),
      messages[2].card,
    ];
    messages.splice(
      0,
      messages.length,
      ...list.map((c, i) => ({
        ...messages[1],
        seq: i + 1,
        text: "",
        card: c,
      })),
    );
  }
  await page.route("**/manage/chat**", (r) => {
    const url = new URL(r.request().url());
    if (r.request().method() === "POST") {
      const m = r.request().postDataJSON();
      messages.push({
        ...m,
        node: me,
        mine: true,
        name: "Mac",
        at: Date.now(),
        seq: messages.length + 1,
        image: !!m.image,
      });
      return r.fulfill({ json: { nonce: m.nonce } });
    }
    const channel = url.searchParams.get("channel");
    const channels = Object.fromEntries(
      ["studio", "events", "board"].map((c) => [
        c,
        messages.filter((m) => m.channel === c).at(-1)?.seq || 0,
      ]),
    );
    return r.fulfill({
      json: {
        enabled: true,
        epoch: "test",
        node: me,
        channels,
        unread: { studio: 2, events: 0, board: 0 },
        items: messages.filter((m) => m.channel === channel).reverse(),
      },
    });
  });
  await page.route("**/manage/nodes", (r) =>
    r.fulfill({
      json: [
        {
          nodeId: me,
          name: "Mac",
          local: true,
          online: true,
          locationName: "工作室",
          hardware: { model: "MacBook Pro", os: "macOS" },
          sharing: {
            enabled: true,
            ready: true,
            peers: [
              { detail: { nodeId: pi, hardware: { model: "Raspberry Pi 3" } } },
            ],
          },
        },
      ],
    }),
  );
  page.on("request", (r) => {
    if (r.method() === "POST" && !r.url().endsWith("/manage/chat"))
      writes.push(new URL(r.url()).pathname);
  });
  if (old) {
    const dir = process.env.qa + "/before";
    await page.route("**/assets/*", (r) =>
      r.fulfill({ path: dir + new URL(r.request().url()).pathname }),
    );
    await page.route(
      (u) => u.pathname === "/",
      (r) => r.fulfill({ path: dir + "/index.html" }),
    );
  }
  await page.goto("/#chat");
  return { messages, writes };
}
test("chat channels, unread state and explicit references", async ({
  page,
}) => {
  const { messages, writes } = await setup(page);
  await expect(page.locator(".message")).toHaveCount(3);
  await expect(page.locator(".navlink.chosen")).toHaveText("聊天");
  await page.locator("textarea").fill("测试新消息");
  await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect(page.locator(".message").last()).toHaveText("测试新消息");
  expect(messages.length).toBe(4);
  await page.getByRole("button", { name: "公告板" }).click();
  await expect(page.locator(".message")).toHaveCount(0);
  await page.locator("textarea").fill("工作室开放");
  await page.getByRole("button", { name: "发布", exact: true }).click();
  await expect(page.locator(".message")).toHaveText("工作室开放");
  await page.getByRole("button", { name: "设备动态" }).click();
  await page.getByLabel("显示动态").uncheck();
  await expect(page.getByText("已隐藏设备动态")).toBeVisible();
  await page.getByRole("button", { name: "工作室", exact: true }).click();
  await page.locator(".reference").first().click();
  await expect(page).toHaveURL(/#a1$/);
  expect(writes).toEqual([]);
});
for (const width of [1380, 390])
  test("chat board viewport " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    for (const old of process.env.GALLERY ? [true, false] : [false]) {
      await page.goto("about:blank");
      await setup(page, old);
      if (!old) {
        await expect(page.locator(".message")).toHaveCount(3);
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth),
        ).toBe(width);
      }
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(350);
      if (process.env.GALLERY)
        await page.screenshot({
          path:
            process.env.qa + "/" + (old ? "before" : "after") + width + ".png",
        });
      await page.unrouteAll({ behavior: "wait" });
    }
  });
test("share a photo, image and reference cards without commands", async ({
  page,
}) => {
  const { messages, writes } = await setup(page);
  const composer = page.locator(".composer");
  await expect(composer).toBeVisible();
  const png = await page.locator(".avatar").first().screenshot();
  await page.route("**/manage/dataset/list", (r) =>
    r.fulfill({
      json: {
        sources: [
          {
            node: me,
            items: [
              {
                id: "demo",
                captured: 1700000000,
                device: "a1",
                printer: "A1",
                task: { name: "测试照片" },
              },
            ],
          },
        ],
      },
    }),
  );
  await page.route("**/manage/dataset/image", (r) =>
    r.fulfill({ body: png, contentType: "image/png" }),
  );
  await page.route("**/api/v1/files", (r) =>
    r.fulfill({
      json: {
        items: [
          {
            sha256: "d".repeat(64),
            uses: [
              { filename: "零件.step", kind: "cached", device: "a1", plate: 1 },
            ],
          },
        ],
      },
    }),
  );
  await page.route("**/api/v1/print-history?*", (r) =>
    r.fulfill({ json: { items: [{ id: 23, task: "定位板" }] } }),
  );
  const choose = async (name: string) => {
    await composer.getByRole("button", { name, exact: true }).click();
    await page.locator("dialog .choice").first().click({ timeout: 4000 });
    await expect(page.locator("dialog[open]")).toHaveCount(0);
  };
  const send = async () => {
    const n = messages.length;
    await composer.getByRole("button", { name: "发送", exact: true }).click();
    await expect.poll(() => messages.length).toBe(n + 1);
  };
  await choose("打印照片");
  await send();
  expect(messages.at(-1).image).toBe(true);
  await composer
    .locator("input[type=file]")
    .setInputFiles({ name: "demo.png", mimeType: "image/png", buffer: png });
  await expect(composer.locator("img")).toBeVisible();
  await choose("工作室文件");
  await send();
  expect(messages.at(-1).card.key).toBe("d".repeat(64));
  await choose("打印任务");
  await send();
  expect(messages.at(-1).card.key).toBe("23");
  await choose("耗材");
  await send();
  expect(messages.at(-1).card.key).toMatch(/^(roll|source|ribbon):/);
  await expect(page.locator(".reference").last()).toContainText(
    messages.at(-1).card.label.split(" · ")[1],
  );
  await page.locator(".reference").last().click();
  await expect(page.locator("dialog[open]")).toContainText("最近位置");
  expect(writes.filter((path) => !path.startsWith("/manage/dataset/"))).toEqual(
    [],
  );
});
test("a lost chat page recovers on an unchanged status without a second send", async ({
  page,
}) => {
  let reads = 0,
    writes = 0;
  await setup(page);
  await expect(page.locator(".message")).toHaveCount(3);
  await page.route("**/manage/chat?channel=studio*", (route) => {
    if (++reads === 1) return route.abort("connectionreset");
    return route.fallback();
  });
  page.on("request", (request) => {
    if (request.method() === "POST") writes++;
  });
  await page.getByRole("button", { name: "公告板" }).click();
  await page.getByRole("button", { name: "工作室", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("读取失败");
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect(page.locator(".message")).toHaveCount(3);
  await expect(page.getByRole("alert")).toHaveCount(0);
  expect(reads).toBe(2);
  expect(writes).toBe(0);
});
test("unread counter and loading, empty and failure states", async ({
  page,
}) => {
  await setup(page);
  await expect(page.locator(".message")).toHaveCount(3);
  await page.goto("about:blank");

  await page.goto("/");
  await page.evaluate(() => localStorage.removeItem("chat.read.test"));
  await page.reload();
  await expect(
    page.locator(".navlink").filter({ hasText: "聊天" }),
  ).toContainText("2");
  if (process.env.GALLERY)
    await page.screenshot({ path: process.env.qa + "/unread.png" });
  await page.locator(".navlink").filter({ hasText: "聊天" }).click();
  await page.getByRole("button", { name: "公告板" }).click();
  await expect(page.getByText("暂无公告")).toBeVisible();
  if (process.env.GALLERY)
    await page.screenshot({ path: process.env.qa + "/empty.png" });
  await page.route("**/manage/chat?channel=studio*", (r) =>
    r.fulfill({ status: 503 }),
  );
  await page.getByRole("button", { name: "工作室", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("读取失败");
  if (process.env.GALLERY)
    await page.screenshot({ path: process.env.qa + "/error.png" });
});
for (const width of [1380, 390])
  test("rich references and photo controls " + width, async ({ page }) => {
    const qa = process.env.CHAT_RICH ? process.env.qa : undefined;
    await page.setViewportSize({ width: 1380, height: 900 });
    await page.goto("/");
    await page.waitForTimeout(650);
    const image = await page.screenshot({ type: "jpeg" });
    await page.setViewportSize({ width, height: 960 });
    for (const old of qa ? [true, false] : [false]) {
      await page.goto("about:blank");
      const { messages } = await setup(page, old, true);
      const capture = async (name: string) => {
        if (qa)
          await page.screenshot({
            path:
              qa + "/" + name + (old ? "-before" : "-after") + width + ".png",
            animations: "disabled",
          });
      };
      await expect(page.locator(".reference")).toHaveCount(4);
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(350);
      await page.mouse.move(1, 1);
      await page.locator(".feed").evaluate((e) => (e.scrollTop = 0));
      await capture("cards");
      if (!old) {
        const sizes = await page
          .locator(".reference")
          .evaluateAll((els) =>
            els.map((e) => [e.clientWidth, e.clientHeight].join("x")),
          );
        expect(new Set(sizes).size).toBe(1);
        await expect(page.locator(".reference .thread-spool")).toBeVisible();
        await expect(page.locator(".reference strong")).toHaveText([
          "Sona06-D5-A1-12up-Re0ddb933b835-c6250445",
          "Bambu Lab A1",
          "PLA Basic · 黑色",
          "定位板 · 第二版.3mf",
        ]);
        expect(
          await page
            .locator(".feed")
            .evaluate((e) => e.scrollWidth - e.clientWidth),
        ).toBeLessThanOrEqual(1);
        const editor = page.locator("textarea");
        await editor.fill("工作室");
        await editor.selectText();
        await page.getByLabel("加粗", { exact: true }).click();
        await expect(editor).toHaveValue("**工作室**");
        await editor.fill("**工作室** *通知* `PLA` <img>");
        await editor.press("Enter");
        await expect(page.locator(".message strong")).toHaveText("工作室");
        await expect(page.locator(".message code")).toHaveText("PLA");
        await expect(page.locator(".message img")).toHaveCount(0);
      }
      messages.splice(
        0,
        messages.length,
        ...messages.slice(0, 2).map((m) => ({ ...m, card: null, image: true })),
      );
      await page.route("**/manage/chat/image/**", (r) =>
        r.fulfill({ body: image, contentType: "image/jpeg" }),
      );
      await page.reload();
      await page.locator(".photo").last().click();
      const dialog = page.locator("dialog[open]");
      await expect(dialog.locator("img")).toBeVisible();
      await page.waitForTimeout(200);
      await capture("photo");
      if (!old) {
        await page.keyboard.press("ArrowLeft");
        await expect(dialog).toContainText("1 / 2");
        const img = dialog.locator("img");
        await expect(img).toBeVisible();
        await img.dblclick();
        await expect(dialog).toContainText("250%");
        const box = (await img.boundingBox())!;
        await page.mouse.move(width / 2, 450);
        await page.mouse.down();
        await page.mouse.move(width / 2 + 50, 470, { steps: 5 });
        await page.mouse.up();
        expect((await img.boundingBox())!.x).toBeGreaterThan(box.x + 10);
        await dialog.getByLabel("适应窗口").click();
        await expect(dialog).toContainText("100%");
        await dialog.getByLabel("向右旋转").click();
        await expect
          .poll(async () => {
            const r = await img.boundingBox();
            return r!.height > r!.width;
          })
          .toBe(true);
        await dialog.getByLabel("下一张").click();
        await expect(dialog).toContainText("2 / 2");
        await expect(img).toBeVisible();
        if (
          width === 390 &&
          page.context().browser()?.browserType().name() === "chromium"
        ) {
          const client = await page.context().newCDPSession(page);
          const touch = (
            type: "touchStart" | "touchMove" | "touchEnd",
            ...xs: number[]
          ) =>
            client.send("Input.dispatchTouchEvent", {
              type,
              touchPoints: xs.map((x, id) => ({ x, y: 470, id })),
            });
          await touch("touchStart", 145, 245);
          await touch("touchMove", 95, 295);
          await touch("touchEnd");
          await expect(dialog).toContainText("200%");
          await dialog.getByLabel("适应窗口").click();
          await touch("touchStart", 110);
          await touch("touchMove", 270);
          await touch("touchEnd");
          await expect(dialog).toContainText("1 / 2");
          await client.detach();
        }
        await page.keyboard.press("Escape");
        await expect(dialog).toHaveCount(0);
      }
      await page.unrouteAll({ behavior: "wait" });
    }
  });

for (const width of [1440, 390])
  test("resident " + width, async ({ page }) => {
    const qa = process.env.SERVICE_GALLERY ? process.env.qa : null;
    await page.setViewportSize({ width, height: 850 });
    for (const old of qa ? [true, false] : [false]) {
      await page.route("**/manage/resident", (r) =>
        r.fulfill({
          json:
            r.request().method() === "POST"
              ? { code: "example" }
              : {
                  members: ["Mac", "Ubuntu", "树莓派 3", "树莓派 5"].map(
                    (name, i) => ({
                      name,
                      key: String(i),
                      priority: [80, 95, null, null][i],
                      online: true,
                      reachable: i === 0,
                      failures: i === 1 ? 3 : 0,
                      voter: true,
                    }),
                  ),
                  enabled: true,
                  owner: "0",
                  term: 247,
                  votes: 4,
                  ballots: 4,
                  phase: "running",
                  quorum: 3,
                  routes: {},
                  uncertain: [],
                },
        }),
      );
      await setup(page, old);
      await expect(page.locator(".message")).toHaveCount(3);
      await page.evaluate(() => document.fonts.ready);
      if (qa)
        await page.screenshot({
          path: qa + "/" + (old ? "before" : "after") + width + ".png",
        });
      if (old) {
        await page.goto("about:blank");
        await page.unrouteAll({ behavior: "wait" });
        continue;
      }
      await expect(page.getByText("常驻服务", { exact: true })).toHaveCount(0);
      await page.evaluate(() => {
        location.hash = "settings";
      });
      await page.getByRole("button", { name: "运行状况" }).click();
      await page.getByText("常驻服务", { exact: true }).click();
      await expect(page.getByText("运行中 · Mac")).toBeVisible();
      await expect(page.getByText("本机收到 4 票，需 3 票")).toBeVisible();
      expect(
        await page
          .locator(".resident")
          .evaluate((el) => el.scrollWidth - el.clientWidth),
      ).toBeLessThan(2);
      if (qa) await page.screenshot({ path: qa + "/dialog" + width + ".png" });
      await page
        .getByRole("button", { name: "绑定", exact: true })
        .first()
        .click();
      await expect(page.getByText("/bind example")).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(page.locator(".resident")).toBeHidden();
    }
  });

for (const width of [1380, 390])
  test("local picker " + width, async ({ page }) => {
    const qa = process.env.PICK_GALLERY ? process.env.qa : null;
    await page.setViewportSize({ width, height: 940 });
    for (const old of qa ? [true, false] : [false]) {
      await setup(page, old);
      await expect(page.locator(".message")).toHaveCount(3);

      let release!: () => void;
      const waiting = new Promise<void>((r) => (release = r));
      const modes: string[] = [];
      const names = ["定位板 · 第二版", "外壳支架", "六角旋钮", "测试底座"];
      for (const url of [
        "**/api/v1/files",
        "**/manage/dataset/list",
        "**/api/v1/print-history?*",
      ]) {
        await page.route(url, async (r) => {
          const mode = r.request().headers()["x-lab-view"] || "default";
          if (!old && url.includes("print-history"))
            expect(new URL(r.request().url()).searchParams.get("limit")).toBe(
              "10",
            );
          modes.push(mode);
          if (!old && mode !== "first") await waiting;
          const data = url.endsWith("files")
            ? {
                items: names.map((name, i) => ({
                  sha256: String(i).repeat(64),
                  uses: [
                    {
                      filename: name + ".3mf",
                      kind: "cached",
                      device: "a1",
                      plate: 1,
                    },
                  ],
                })),
              }
            : url.endsWith("list")
              ? {
                  refreshing: mode === "first",
                  sources: [
                    {
                      node: me,
                      name: "Mac",
                      items: names.map((name, i) => ({
                        id: String(i),
                        printer: "A1",
                        task: { name },
                        captured: 1700000000 - i,
                      })),
                    },
                  ],
                }
              : { items: names.map((task, i) => ({ id: 23 + i, task })) };
          await r
            .fulfill({
              json: data,
              headers: { "X-Lab-Refreshing": mode === "first" ? "1" : "0" },
            })
            .catch(() => {});
        });
      }
      await page.route("**/manage/dataset/thumb", (r) =>
        r.fulfill({
          path: "dist/sample-top.svg",
          contentType: "image/svg+xml",
        }),
      );
      try {
        for (const [index, title] of [
          "工作室文件",
          "耗材",
          "打印任务",
          "打印照片",
          "设备",
        ].entries()) {
          await page
            .locator(".composer")
            .getByRole("button", { name: title, exact: true })
            .click();
          const dlg = page.locator("dialog[open]");
          await expect(dlg.locator(".choice").first()).toBeVisible({
            timeout: 3500,
          });
          if (qa) {
            await page.waitForTimeout(160);
            await page.screenshot({
              path:
                qa +
                "/" +
                index +
                (old ? "-before" : "-after") +
                width +
                ".png",
            });
          }
          if (!old) {
            expect(
              await dlg.evaluate((el) => el.scrollWidth - el.clientWidth),
            ).toBeLessThan(2);
            if (index === 0) {
              await dlg.locator("input[placeholder]").first().fill("旋钮");
              await expect(dlg.locator(".choice")).toHaveCount(1);
              await dlg.locator(".choice").click();
              await expect(page.locator(".composer")).toContainText("旋钮");
              continue;
            }
          }
          await page.keyboard.press("Escape");
          await expect(dlg).toHaveCount(0);
        }
        if (!old)
          expect(
            modes.filter((m) => m === "first").length,
          ).toBeGreaterThanOrEqual(3);
      } finally {
        release();
        await page.goto("about:blank");
        await page.unrouteAll({ behavior: "wait" });
      }
    }
  });

test("Telegram link opens only the specified studio device", async ({
  page,
}) => {
  for (const old of process.env.LINK_GALLERY ? [true, false] : [false]) {
    const { writes } = await setup(page, old, true);
    await expect(page.locator(".reference").first()).toBeVisible();
    await page.evaluate(
      (hash) => (location.hash = hash),
      "device/" + me + "/a1",
    );
    if (old) await page.waitForTimeout(500);
    else await expect(page).toHaveURL(/#a1$/);
    if (process.env.LINK_GALLERY)
      await page.screenshot({
        path: process.env.qa + "/" + (old ? "old" : "new") + ".png",
      });
    if (!old) {
      await page.evaluate(
        (hash) => (location.hash = hash),
        "device/" + pi + "/a1",
      );
      await expect(page.getByText("链接无效或目标暂不可用")).toBeVisible();
      const key = Buffer.from(
        JSON.stringify([me, "a1", "AMS Lite 1 · 1"]),
      ).toString("base64url");
      await page.evaluate((hash) => (location.hash = hash), "material/" + key);
      await expect(
        page.getByRole("dialog").getByText("查看设备"),
      ).toBeVisible();
      await page.keyboard.press("Escape");
      await page.route("**/api/v1/print-history/116", (r) =>
        r.fulfill({
          json: {
            device: "a1",
            id: 116,
            task: "Sona-TG-116",
            printer: "A1",
            state: "FINISH",
            first: 1700000000,
            ended: 1700000200,
          },
        }),
      );
      await page.evaluate(
        (hash) => (location.hash = hash),
        "task/" + me + "/116",
      );
      await expect(
        page.getByText("Sona-TG-116", { exact: true }).first(),
      ).toBeVisible();
      await page.evaluate(
        (hash) => (location.hash = hash),
        "file/" + "c".repeat(64),
      );
      await expect(page).toHaveURL(/#files$/);
      expect(writes).toEqual([]);
    }
    await page.goto("about:blank");
    await page.unrouteAll({ behavior: "wait" });
  }
});
test("picker keeps the original unloaded roll after a slot swap and resolves a ribbon link", async ({
  page,
}) => {
  const { messages } = await setup(page);
  const roll = {
    id: "c".repeat(24),
    identified: true,
    name: "PLA Original",
    type: "PLA",
    color: "223344",
    device: "A1",
    deviceId: "a1",
    slot: "AMS 1 · 1",
    loaded: false,
    lastSeen: 1700000000,
    firstSeen: 1690000000,
    remaining: 40,
    remainingAt: 1700000000,
    remainingSupported: true,
  };
  const ribbon = {
    ...roll,
    id: "e".repeat(24),
    kind: "ribbon",
    physical: "f".repeat(64),
    name: "色带",
    slot: "色带",
    device: "Photo",
    deviceId: "photo",
  };
  await page.route("**/api/v1/materials", (r) =>
    r.fulfill({
      json: {
        items: [
          roll,
          {
            ...roll,
            id: "d".repeat(24),
            loaded: true,
            name: "PLA Replacement",
          },
        ],
        ribbons: [ribbon],
      },
    }),
  );
  await page
    .locator(".composer")
    .getByRole("button", { name: "耗材", exact: true })
    .click();
  await expect(page.locator("dialog .supply.choice")).toHaveCount(3);
  await page.locator("dialog[open] input[type=search]").fill("Original");
  await page.locator("dialog .supply.choice").click({ timeout: 3000 });
  expect(messages).toHaveLength(3);
  await page
    .locator(".composer")
    .getByRole("button", { name: "发送", exact: true })
    .click();
  await expect.poll(() => messages.at(-1).card?.key).toBe("roll:" + roll.id);
  await page
    .locator(".reference")
    .filter({ hasText: roll.name })
    .click({ timeout: 4000 });
  await expect(page.locator("dialog[open] h2")).toHaveText(roll.name);
  await page.getByLabel("关闭耗材详情").click();
  const key = Buffer.from(
    JSON.stringify([me, "photo", "ribbon:" + ribbon.physical + ":色带"]),
  ).toString("base64url");
  await page.evaluate((hash) => (location.hash = hash), "material/" + key);
  await expect(page.locator("dialog[open] h2")).toHaveText("色带");
});
test("picker paginates beyond twenty jobs into draft only", async ({
  page,
}) => {
  const { messages } = await setup(page);
  await page.route("**/api/v1/print-history?*", (r) => {
    const start =
      Number(new URL(r.request().url()).searchParams.get("before") || 31) - 1;
    return r.fulfill({
      json: {
        items: Array.from({ length: 10 }, (_, i) => ({
          id: start - i,
          task: "History-" + (start - i),
          seen: 1700000000,
        })),
        more: start > 10,
      },
    });
  });
  await page
    .locator(".composer")
    .getByRole("button", { name: "打印任务", exact: true })
    .click();
  const dlg = page.locator("dialog[open]");
  for (const n of [10, 20]) {
    await expect(dlg.locator(".choice")).toHaveCount(n);
    await dlg.locator(".older").click();
  }
  await expect(dlg.locator(".choice")).toHaveCount(30);
  await dlg.getByPlaceholder("搜索打印任务").fill("History-8");
  await dlg.locator(".choice").click();
  await expect(page.locator(".composer")).toContainText("History-8");
  expect(messages).toHaveLength(3);
});
