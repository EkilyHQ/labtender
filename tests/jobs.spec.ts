import { test, expect } from "@playwright/test";
test("direct preview, top view, layers and camera", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const details: string[] = [];
  page.on("request", (r) => {
    if (/\/job\/sample$/.test(r.url())) details.push(r.url());
  });
  await page.goto("/");
  await expect(page.getByAltText("当前切片预览")).toBeVisible();
  await page.locator(".device").first().click();
  await expect(page.locator(".job")).toHaveCount(0);
  expect(details).toHaveLength(0);
  await page.locator("button.task-line").click();
  await expect(page.getByText(/42.6 g/)).toBeVisible();
  expect(details).toHaveLength(1);
  await page.getByRole("button", { name: "俯视图" }).click();
  await expect(page.getByAltText("当前切片预览")).toHaveAttribute(
    "src",
    /\/top$/,
  );
  await page.getByRole("button", { name: "逐层路径" }).click();
  await expect(page.getByLabel("预览层")).toHaveValue("200");
  await page.getByRole("button", { name: "当前层" }).click();
  await expect(page.getByLabel("预览层")).toHaveValue("136");
  await page.getByLabel("单层").check();
  await page.getByRole("button", { name: "全屏预览" }).click();
  await expect(page.locator(".job.large")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator(".job.large")).toHaveCount(0);
  expect(
    await page.evaluate(() => document.body.scrollWidth),
  ).toBeLessThanOrEqual(320);
  await page.locator("button.task-line").click();
  await expect(page.locator(".job")).toHaveCount(0);
  await expect(page.getByRole("switch")).toBeVisible();
});
test("file failures leave printer art and telemetry intact", async ({
  page,
}) => {
  await page.route("**/job/**", (r) => r.fulfill({ status: 503 }));
  await page.goto("/");
  await expect(page.locator(".thumbnail svg")).toBeVisible();
  await page.locator(".device").first().click();
  await page.locator("button.task-line").click();
  await expect(page.getByRole("alert")).toContainText("当前切片暂不可用");
  await expect(page.getByText("68%", { exact: true })).toBeVisible();
  await page.unroute("**/job/**");
  await page.getByText("重试").click();
  await expect(page.getByAltText("当前切片预览")).toBeVisible();
});
