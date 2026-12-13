import { test, expect } from "@playwright/test";
test("overview opens exact pending photo, paginates, and refreshes after labeling", async ({
  page,
}) => {
  const items = Array.from({ length: 6 }, (_, i) => ({
    id: String(i).repeat(32),
    source: "auto",
    origin: "ended",
    captured: 1797145500 - i * 60,
    label: i === 5 ? "clear" : "pending",
  }));
  let edited = "";
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: true } }),
  );
  await page.route("**/manage/bed/*", (r) => {
    const { device, id, label } = r.request().postDataJSON();
    expect(r.request().headers()["x-labtender"]).toBe("manage");
    if (r.request().url().endsWith("/photo"))
      return r.fulfill({
        json: {
          image:
            "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='50' height='40'/%3E",
        },
      });
    if (label) {
      edited = id;
      items.find((i) => i.id === id)!.label = label;
    }
    return r.fulfill({
      json: { items: device === "a1" ? items : [], limit: 500 },
    });
  });
  await page.goto("/");
  const region = page.getByRole("region", { name: "待标注照片" });
  await expect(region).toContainText("5 张");
  await expect(region.locator("img")).toHaveCount(4);
  await region.getByLabel("下一页照片").click();
  await expect(region.locator("img")).toHaveCount(1);
  await region.locator(".photos button").click();
  const dialog = page.getByRole("dialog", { name: "清床标注" });
  await expect(
    dialog.getByRole("button", { name: "待标注 5" }),
  ).toHaveAttribute("aria-pressed", "true");
  await dialog.getByRole("button", { name: "有残留" }).click();
  await expect(dialog).toContainText("标注已保存");
  expect(edited).toBe(items[4].id);
  await page.keyboard.press("Escape");
  await expect(region).toContainText("4 张");
  await expect(region.locator("img")).toHaveCount(4);
  await expect(region.locator(".pages")).toHaveCount(0);
});
test("read-only overview does not request bed samples", async ({ page }) => {
  let calls = 0;
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: false } }),
  );
  page.on("request", (r) => {
    if (r.url().includes("/manage/bed/")) calls++;
  });
  await page.goto("/");
  await expect(page.locator(".device").first()).toBeVisible();
  await expect(page.getByRole("region", { name: "待标注照片" })).toHaveCount(0);
  expect(calls).toBe(0);
});
