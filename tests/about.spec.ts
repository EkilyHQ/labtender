import { test, expect, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";

const version = JSON.parse(readFileSync("package.json", "utf8")).version;
const repo = "https://github.com/EkilyHQ/labtender";
const license = readFileSync("LICENSE", "utf8").trim();
const notices = readFileSync("THIRD_PARTY_NOTICES.txt", "utf8")
  .trim()
  .split(/^## /m)
  .filter(Boolean)
  .map((entry) => ({
    name: entry.slice(0, entry.indexOf("\n")).trim(),
    text: entry.slice(entry.indexOf("\n") + 1).trim(),
  }));

async function openAbout(page: Page, url = "/#settings") {
  await page.goto(url);
  const tab = page.getByRole("tab", { name: "关于", exact: true });
  await tab.click();
  await expect(tab).toHaveAttribute("aria-selected", "true");
  const panel = page.getByRole("tabpanel", { name: "关于" });
  await expect(panel).toBeVisible();
  await expect(tab).toHaveAttribute(
    "aria-controls",
    (await panel.getAttribute("id"))!,
  );
  await expect(panel.getByRole("heading", { name: /Labtender/ })).toContainText(
    "v" + version,
  );
  await expect(panel.getByText("添加设备", { exact: true })).toHaveCount(0);
  return panel;
}

for (const standalone of [false, true]) {
  test(
    (standalone ? "standalone" : "embedded") +
      " settings show local software details and bundled notices offline",
    async ({ page }) => {
      if (standalone)
        await page.clock.setFixedTime(new Date("2026-12-21T03:00:00Z"));
      const external: string[] = [];
      await page.route(/^https?:\/\/(?!127\.0\.0\.1:)/, (route) => {
        external.push(route.request().url());
        return route.abort();
      });
      const panel = await openAbout(
        page,
        standalone ? "http://127.0.0.1:18185/" : "/#settings",
      );
      await expect(
        panel
          .locator("dt")
          .filter({ hasText: "服务版本" })
          .locator("..")
          .locator("dd"),
      ).toHaveText("v" + version);
      for (const [label, path] of [
        ["项目源码", ""],
        ["版本发布", "/releases"],
        ["使用文档", "#readme"],
        ["问题反馈", "/issues"],
      ]) {
        const link = panel.getByRole("link", { name: label });
        await expect(link).toHaveAttribute("href", repo + path);
        await expect(link).toHaveAttribute("target", "_blank");
        await expect(link).toHaveAttribute("rel", /noopener/);
      }
      await page.context().setOffline(true);
      await panel.getByRole("button", { name: "MIT 许可协议" }).press("Enter");
      await expect(panel.locator("pre:visible")).toHaveText(license);
      await panel.getByRole("button", { name: "第三方开源声明" }).click();
      const select = panel.getByRole("combobox", { name: "开源组件" });
      await expect(select.locator("option")).toHaveText(
        notices.map((lib) => lib.name),
      );
      expect(notices.map((lib) => lib.name)).toEqual(
        expect.arrayContaining([
          "shadcn-vue",
          "Tailwind CSS",
          "Vue",
          "Reka UI",
          "VueUse",
          "Lucide",
          "Class Variance Authority",
          "clsx",
          "cn",
          "ohash",
          "@noble/hashes",
          "Three.js",
        ]),
      );
      for (const [index, lib] of notices.entries()) {
        await select.selectOption({ index });
        await expect(panel.locator("pre:visible")).toHaveText(lib.text);
      }
      await panel.getByRole("button", { name: "第三方开源声明" }).click();
      await expect(panel.locator("pre:visible")).toHaveCount(0);
      expect(external).toEqual([]);
    },
  );
}

test("About keeps the UI version distinct from the local host even on a narrow dark dashboard", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 740 });
  await page.emulateMedia({ colorScheme: "dark" });
  await page.route("**/manage/nodes", async (route) => {
    const nodes = await (await route.fetch()).json();
    const local = nodes.find((node: { local: boolean }) => node.local);
    Object.assign(local, {
      name: "跨网络主机".repeat(8),
      version: "0.0.2",
      hardware: { os: "TestOS".repeat(20), arch: "aarch64" },
    });
    await route.fulfill({
      json: [
        { ...local, local: false, version: "0.0.1", nodeId: "p".repeat(32) },
        local,
      ],
    });
  });
  const panel = await openAbout(page);
  await expect(panel).toContainText("v0.0.2");
  await expect(panel).not.toContainText("v0.0.1");
  await expect(panel.getByRole("status")).toContainText(
    "请保存编辑内容后刷新页面",
  );
  await panel.getByRole("button", { name: "第三方开源声明" }).click();
  await panel.getByLabel("开源组件").selectOption({
    label: notices.find((lib) => lib.name.includes("Open CASCADE"))!.name,
  });
  await expect(panel.locator("pre:visible")).toContainText(
    "GNU LESSER GENERAL PUBLIC LICENSE",
  );
  for (const width of [320, 375, 540, 741, 960, 961, 1366]) {
    await page.setViewportSize({ width, height: 810 });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toEqual(width);
    expect(
      await panel
        .locator("pre:visible")
        .evaluate((el) => el.scrollWidth - el.clientWidth),
    ).toBeLessThanOrEqual(1);
  }
});

test("a failed local report does not invent the service version or remove About", async ({
  page,
}) => {
  await page.route("**/manage/nodes", (route) =>
    route.fulfill({ status: 503 }),
  );
  const panel = await openAbout(page);
  await expect(
    panel
      .locator("dt")
      .filter({ hasText: "服务版本" })
      .locator("..")
      .locator("dd"),
  ).toHaveText("暂未获取");
  await expect(panel.getByText("MIT 许可协议")).toBeVisible();
});

test("the fallback settings show licensing without any management request", async ({
  page,
}) => {
  const admin: string[] = [];
  await page.route("**/api/v1/access", (route) =>
    route.fulfill({ json: { manage: false } }),
  );
  await page.route("**/manage/**", (route) => {
    admin.push(route.request().url());
    return route.abort();
  });
  await page.goto("/#settings");
  const about = page.getByRole("region", { name: "关于 Labtender" });
  await expect(about).toBeVisible();
  await about.getByRole("button", { name: "MIT 许可协议" }).click();
  await expect(about.locator("pre:visible")).toHaveText(license);
  expect(admin).toEqual([]);
});

test("returning to About shows the saved host and waits for a fresh local version", async ({
  page,
}) => {
  let defer = false;
  let resume!: () => void;
  const wait = new Promise<void>((resolve) => {
    resume = resolve;
  });
  await page.route("**/manage/nodes", async (route) => {
    const nodes = await (await route.fetch()).json();
    const local = nodes.find((n: { local: boolean }) => n.local);
    if (defer) {
      await wait;
      local.version = "0.0.7";
    }
    await route.fulfill({ json: nodes });
  });
  const panel = await openAbout(page);
  await expect(panel).toContainText("服务版本v" + version);
  await page.getByRole("button", { name: "总览", exact: true }).click();
  await expect(panel).not.toBeVisible();
  defer = true;
  await page.getByRole("button", { name: "选项", exact: true }).click();
  await page.getByRole("tab", { name: "关于" }).click();
  try {
    await expect(panel).toContainText("上次记录的服务版本v" + version);
    await expect(panel.getByText(/前端版本不同/)).toHaveCount(0);
  } finally {
    resume();
  }
  await expect(panel).toContainText("服务版本v0.0.7");
  await expect(panel).not.toContainText("上次记录");
});
