import { test, expect } from "@playwright/test";
test("local logo and text sync across views and can be restored", async ({
  page,
  browser,
}) => {
  const mobile = await browser.newPage({
    viewport: { width: 390, height: 844 },
  });
  await mobile.goto("http://127.0.0.1:18184/");
  await page.setViewportSize({ width: 1360, height: 768 });
  await page.goto("/");
  await expect(page.locator(".sidebar-status")).toBeInViewport();
  await expect(page.locator("main .pi-status")).toHaveCount(0);
  await expect(mobile.locator(".pi-status:visible")).toHaveCount(0);
  await page.getByRole("button", { name: "设置", exact: true }).click();
  await page.getByRole("tab", { name: "看板外观" }).click();
  const file = page.locator("input[type=file]");
  await file.setInputFiles({
    name: "bad.png",
    mimeType: "image/png",
    buffer: Buffer.from("bad"),
  });
  await expect(page.getByText("图片无法读取，请换一张图片")).toBeVisible();
  await file.setInputFiles("public/mark.svg");
  await page.getByLabel("看板名称").fill("测试实验室");
  await page.getByRole("button", { name: "保存外观" }).click();
  await expect(page.locator(".brand span")).toHaveText("测试实验室");
  await expect(mobile.locator(".mobile span")).toHaveText("测试实验室", {
    timeout: 7000,
  });
  await page.reload();
  await page.getByRole("tab", { name: "看板外观" }).click();
  await expect(page.locator(".brand img")).toHaveAttribute(
    "src",
    /^data:image\/png/,
  );
  await expect
    .poll(() =>
      page
        .locator(".brand img")
        .evaluate((img: HTMLImageElement) => img.naturalWidth),
    )
    .toBe(128);
  await page.getByRole("button", { name: "恢复默认" }).click();
  await page.getByRole("button", { name: "保存外观" }).click();
  await expect(mobile.locator(".mobile span")).toHaveText("Labtender", {
    timeout: 7000,
  });
  await expect(page.locator(".brand img")).toHaveAttribute("src", "/mark.svg");
  await mobile.close();
});
