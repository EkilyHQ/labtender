import { test, expect } from "@playwright/test";

test("逐卷价格与战报明细", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "耗材库", exact: true }).click();
  const cards = page.locator(".supply:not(.ribbon)").filter({ hasText: "49%" });
  await cards.first().click();
  const input = page.getByLabel("每卷价格");
  const grams = page.getByLabel("每卷净重");
  await expect(grams).toHaveValue("1000");
  await grams.fill("500");
  await input.fill("59.25");
  await page.locator("dialog form button").click();
  await expect(page.locator("dialog form")).toContainText("已保存");
  await expect(cards.first()).toContainText("0.1185 元 / 克");
  await page.reload();
  await cards.first().click();
  await expect(input).toHaveValue("59.25");
  await expect(grams).toHaveValue("500");
  await page.keyboard.press("Escape");
  await page
    .locator(".supply:not(.ribbon)")
    .filter({ hasNotText: "49%" })
    .filter({ hasText: "%" })
    .first()
    .click();
  await expect(input).toBeEnabled();
  await expect(input).toHaveValue("");
  await page.keyboard.press("Escape");
  await cards.first().click();
  await expect(input).toHaveValue("59.25");
  await input.fill("");
  await page.locator("dialog form button").click();
  await expect(page.locator("dialog form")).toContainText("已清除");
  await page.keyboard.press("Escape");
  await expect(cards.first()).not.toContainText("元 / 克");
  await page.goto("/#");
  await page.getByRole("button", { name: "战报明细" }).click();
  const extra = page.locator(".report-dialog .extra");
  await expect(extra).toContainText("彩虹税");
  await extra.getByText("按地点汇总").click();
  await expect(extra).toContainText("按设备查看");
});

test("其他主机改价后自动刷新，编辑中保留草稿并拒绝过期保存", async ({
  page,
}) => {
  await page.clock.install();
  await page.goto("/#materials");
  const dialog = page.getByRole("dialog");
  const input = page.getByLabel("每卷价格");
  await page
    .locator(".supply:not(.ribbon)")
    .filter({ hasText: "49%" })
    .first()
    .click();
  await expect(input).toBeEnabled();
  let revision = "v2";
  await page.route("**/manage/material-prices?spool=*", (r) =>
    r.fulfill({ json: { revision, amount: 98 } }),
  );
  await page.clock.fastForward(8100);
  await expect(input).toHaveValue("98");
  await input.fill("100");
  revision = "v3";
  await page.clock.fastForward(8100);
  await expect(dialog).toContainText("其他成员已改价");
  await expect(input).toHaveValue("100");
  await expect(dialog.locator("form button")).toBeDisabled();
});
