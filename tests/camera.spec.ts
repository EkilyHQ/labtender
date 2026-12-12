import { expect, test } from "@playwright/test";

test("camera can pause without pausing telemetry or disabling manual refresh", async ({
  page,
}) => {
  const requests: string[] = [];
  await page.route("**/api/v1/events", (r) => r.abort());
  await page.route("**/api/v1/overview", async (r) => {
    const response = await r.fetch();
    await r.fulfill({ json: { ...(await response.json()), demo: false } });
  });
  await page.route("**/snapshot?*", (r) => {
    requests.push(new URL(r.request().url()).search);
    return r.fulfill({
      path: "public/mark.svg",
      contentType: "image/svg+xml",
      headers: { "x-captured-at": String(Date.now() / 1000) },
    });
  });
  await page.goto("/#a1");
  const toggle = page.getByRole("switch", { name: "自动刷新" });
  await expect(toggle).toBeChecked();
  const frame = page.locator(".frame img");
  await expect(frame).toBeVisible();
  const original = await frame.getAttribute("src");
  await toggle.click();
  await expect(toggle).not.toBeChecked();
  await page.waitForTimeout(5300);
  expect(requests).toEqual(["?manual=false"]);
  await expect(frame).toHaveAttribute("src", original!);
  await page.getByTitle("刷新画面").click();
  await expect(frame).not.toHaveAttribute("src", original!);
  expect(requests).toEqual(["?manual=false", "?manual=true"]);
  await page.reload();
  await expect(toggle).not.toBeChecked();
  await expect(page.getByText("点击刷新按钮获取画面")).toBeVisible();
  expect(requests).toHaveLength(2);
  await toggle.click();
  await expect(frame).toBeVisible();
  expect(requests.at(-1)).toBe("?manual=false");
});
