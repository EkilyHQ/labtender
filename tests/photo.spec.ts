import { test, expect } from "@playwright/test";
for (const width of [320, 1268]) {
  test(
    "photo printer shows job format and history without a placeholder " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 850 });
      await page.goto("/#photo");
      await expect(page.locator(".past")).toHaveCount(3);
      await expect(page.locator(".workspace > section > svg")).toHaveCount(0);
      await expect(page.locator(".past").nth(1)).toContainText("URF");
      const tags = page.locator(".past .name small");
      await expect(tags).toHaveCount(3);
      // WebKit may advance the panel's entrance animation between rect reads.
      await expect
        .poll(() =>
          tags.evaluateAll((nodes) => {
            const x = nodes.map((node) => node.getBoundingClientRect().left);
            return Math.max(...x) - Math.min(...x);
          }),
        )
        .toBe(0);
      for (const text of await page.locator(".past time").allTextContents())
        expect(text.trim()).toMatch(/\s\d\d:\d\d$/);
      await page.locator(".past .history-line").first().click();
      await expect(
        page.getByRole("dialog").getByText("image/jpeg"),
      ).toBeVisible();
      await page.keyboard.press("Escape");
      await page.locator(".past .history-line").nth(1).click();
      await expect(page.getByRole("dialog")).toHaveCount(1);
      await expect(page.getByRole("dialog")).toContainText("image/urf");
      await expect(page.getByText("最后层数")).toHaveCount(0);
      await expect(page.locator(".photo-tasks")).not.toContainText("切片");
      expect(await page.evaluate(() => document.body.scrollWidth)).toBe(width);
    },
  );
}
test("photo current jobs, offline and missing tasks", async ({ page }) => {
  await page.route("**/api/v1/events*", (r) => r.abort());
  const jobs = [
    { task: "sample.jpg", state: "RUNNING", format: "image/jpeg" },
    { task: "sample.jpg", state: "QUEUED", format: "image/urf" },
  ];
  let mode = "active";
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    const d = data.devices.find((p: { kind: string }) => p.kind === "photo");
    Object.assign(d, {
      state: "RUNNING",
      online: mode !== "offline",
      jobsError: mode === "error",
      photoJobs: mode === "active" ? jobs : undefined,
    });
    await r.fulfill({ json: data });
  });
  await page.goto("/#photo");
  await expect(page.locator(".now")).toHaveCount(2);
  await expect(page.locator(".now").first()).toContainText("打印中");
  await expect(page.locator(".now").last()).toContainText("排队中");
  mode = "error";
  await page.reload();
  await expect(page.getByRole("alert")).toContainText("无法读取任务");
  await expect(page.locator(".past")).toHaveCount(3);
  mode = "offline";
  await page.reload();
  await expect(page.getByText("设备未连接")).toBeVisible();
  await expect(page.locator(".now")).toHaveCount(0);
  await page.route("**/print-history?*", (r) =>
    r.fulfill({ json: { items: [], more: false } }),
  );
  await page.reload();
  await expect(page.getByText("暂无打印记录")).toBeVisible();
});
