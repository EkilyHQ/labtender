import { test, expect } from "@playwright/test";

test("setup ignores remote dashboard URLs and generates only opted-in options", async ({
  page,
}) => {
  await page.route("**/manage/nodes", (r) =>
    r.fulfill({
      json: [
        {
          local: true,
          network: { dashboardUrl: "http://test-lab.local:8080/" },
        },
      ],
    }),
  );
  const posts: string[] = [];
  page.on("request", (r) => {
    if (r.method() !== "GET") posts.push(r.url());
  });
  await page.goto("/#settings");
  const agent = page.getByRole("tab", { name: "智能体" });
  await agent.click();
  const panel = page.getByRole("tabpanel", { name: "智能体" });
  await expect(panel.getByRole("link", { name: "下载安装包" })).toHaveCount(0);
  await expect(panel.locator("code")).toHaveText([
    "EkilyHQ/labtender",
    "http://127.0.0.1:18184",
  ]);
  await expect(panel.getByRole("radiogroup", { name: "工具权限" })).toHaveCount(
    0,
  );
  await expect(panel).not.toContainText(
    /python3|pip install|--save-for-plugin|codex plugin marketplace/,
  );
  await expect(panel).toContainText("Ekily Lab");
  await expect(panel).toContainText("请用 Labtender 配置看板连接");
  await expect(panel).toContainText("每次开印都要单独确认");
  await page.evaluate(() =>
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: (v: string) => sessionStorage.setItem("clipboard", v),
      },
    }),
  );
  await panel.getByRole("button", { name: "复制GitHub 仓库" }).click();
  await expect(panel.getByText("已复制")).toBeVisible();
  expect(
    await page.evaluate(() => sessionStorage.getItem("clipboard")),
  ).toEqual("EkilyHQ/labtender");
  await panel.getByRole("radio", { name: "Codex CLI" }).check();
  await expect(panel.getByRole("link", { name: "下载安装包" })).toHaveCount(0);
  await expect(panel.locator("code").first()).toHaveText(
    "codex mcp add labtender --url http://127.0.0.1:18184/mcp",
  );
  await expect(panel).not.toContainText("pip install");
  await panel.getByRole("radio", { name: "Claude Code" }).check();
  await expect(panel.locator("code").first()).toHaveText(
    "claude mcp add --scope user --transport http labtender http://127.0.0.1:18184/mcp",
  );
  await panel.getByRole("radio", { name: "Codex CLI" }).check();
  await panel.getByRole("radio", { name: "可排队" }).check();
  await expect(panel.getByRole("link", { name: "下载安装包" })).toHaveAttribute(
    "href",
    "/assets/labtender-mcp.zip",
  );
  const zip = await page.request.get("/assets/labtender-mcp.zip");
  expect(zip.ok()).toBeTruthy();
  expect((await zip.body()).subarray(0, 4)).toEqual(
    Buffer.from([80, 75, 3, 4]),
  );
  const command = panel.locator("code").nth(1);

  await expect(command).toContainText("codex mcp add labtender --");
  await expect(command).not.toContainText("--save-for-plugin");
  await expect(command).toContainText(
    "--url http://127.0.0.1:18184 --mode queue",
  );
  await expect(command).toContainText('--root "$HOME/Labtender"');
  await panel.getByRole("radio", { name: "Claude Code" }).check();
  await panel.getByRole("radio", { name: "可排队" }).check();
  await expect(command).toContainText(
    "claude mcp add --scope user --transport stdio labtender --",
  );
  await expect(command).toContainText('--mode queue --root "$HOME/Labtender"');
  await panel.getByRole("radio", { name: "可开印" }).check();
  await expect(command).toContainText("--mode print");
  await expect(panel).toContainText("每次开印");
  await panel.getByRole("radio", { name: "Codex 插件" }).check();
  await expect(command).toHaveText("http://127.0.0.1:18184");
  await expect(panel).not.toContainText("--root");
  // Without a secure context the browser may also deny execCommand.
  await page.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", { value: undefined });
    document.execCommand = () => false;
  });
  await panel.getByRole("button", { name: "复制看板地址" }).click();
  await expect(panel.getByText("请手动复制")).toBeVisible();
  expect(await page.evaluate(() => getSelection()?.toString())).toEqual(
    await command.innerText(),
  );
  expect(posts).toEqual([]);
});

test("private and embedded setup never include commands from a malformed node", async ({
  page,
}) => {
  await page.route("**/manage/nodes", (r) =>
    r.fulfill({
      json: [
        {
          local: true,
          network: { dashboardUrl: "http://lab.local:8080/;echo INJECT" },
        },
      ],
    }),
  );
  for (const base of ["/#settings", "http://127.0.0.1:18185/"]) {
    await page.goto(base);
    await page.getByRole("tab", { name: "智能体" }).click();
    const cmd = page.locator("#panel-2 code").nth(1);
    await expect(cmd).toContainText(
      base[0] === "/" ? "127.0.0.1:18184" : "127.0.0.1:8080",
    );
    await expect(cmd).not.toContainText("INJECT");
    await page.getByRole("radio", { name: "Codex CLI" }).check();
    await expect(cmd).not.toContainText("INJECT");
    await expect(page.locator("#panel-2 code").first()).toContainText("/mcp");
    await expect(page.locator("#panel-2 code").first()).not.toContainText(
      "INJECT",
    );
    const response = await page.request.get(
      new URL("/assets/labtender-mcp.zip", page.url()).href,
    );
    expect(response.status()).toEqual(200);
  }
});

test("every tab lines up with the active indicator on desktop, tablet and phone", async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: "reduce", colorScheme: "dark" });
  await page.goto("/#settings");
  await page.getByRole("tab", { name: "智能体" }).click();
  for (const width of [
    320, 360, 390, 450, 559, 560, 620, 740, 741, 880, 960, 1024, 1237,
  ]) {
    await page.setViewportSize({ width, height: 800 });
    for (const client of ["Claude Code", "Codex 插件"]) {
      await page.getByRole("radio", { name: client }).check();
      if (client === "Claude Code")
        await page.getByRole("radio", { name: "可开印" }).check();
      expect(
        await page
          .locator(".agent")
          .evaluate((el) => el.scrollWidth - el.clientWidth),
        client + " " + width,
      ).toBe(0);
    }
    // Reka positions the indicator after the tab strip has been resized.
    const active = page.getByRole("tab", { selected: true });
    await expect(active).toHaveAccessibleName("智能体");
    await expect
      .poll(
        () =>
          active.evaluate((el) => {
            const line = el
              .parentElement!.querySelector('[data-slot="tabs-indicator"]')
              ?.getBoundingClientRect();
            const tab = el.getBoundingClientRect();
            if (!line || line.height === 0) return Infinity;
            return Math.max(
              Math.abs(line.x - tab.x),
              Math.abs(line.width - tab.width),
              Math.abs(line.bottom - tab.bottom),
            );
          }),
        { message: "选中指示线未对齐 " + width },
      )
      .toBeLessThanOrEqual(1);
    const layout = await active.evaluate((el) => ({
      overflow: document.documentElement.scrollWidth - innerWidth,
      clip: [...el.parentElement!.querySelectorAll("button")].filter(
        (b) =>
          b.scrollWidth > b.clientWidth + 1 ||
          b.scrollHeight > b.clientHeight + 1,
      ).length,
    }));
    expect(layout.overflow, String(width)).toBe(0);
    expect(layout.clip, String(width)).toBe(0);
  }
});

test("connection instructions handle waiting and unavailable name resolution", async ({
  page,
}) => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/manage/nodes", async (route) => {
    await gate;
    await route.abort();
  });
  await page.goto("/#settings");
  await page.getByRole("tab", { name: "智能体" }).click();
  const panel = page.getByRole("tabpanel", { name: "智能体" });
  release();
  await expect(panel.locator("code").nth(1)).toHaveText(
    "http://127.0.0.1:18184",
  );
  await expect(
    panel.getByRole("button", { name: "复制看板地址" }),
  ).toBeVisible();
});
