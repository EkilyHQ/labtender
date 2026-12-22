import { test, expect, type Page } from "@playwright/test";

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

// Virtual time must advance on the publisher and dashboard together. A
// 16-second gap in the publisher deliberately makes every editor read-only.
async function priceDashboard(page: Page) {
  await page.clock.install();
  const data = await (await page.request.get("/api/v1/overview")).json();
  await page.addInitScript(() => {
    Object.assign(window, {
      EventSource: class extends EventTarget {
        constructor() {
          super();
          (window as any).priceFeed = this;
        }
        close() {}
      },
    });
  });
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.goto("/#materials");
  return async (seconds: number) => {
    data.timestamp += seconds;
    await page.evaluate(
      (value) =>
        (window as any).priceFeed.onmessage({
          data: JSON.stringify({ seq: 0, full: value }),
        }),
      data,
    );
  };
}

test("其他主机改价后自动刷新，编辑中保留草稿并拒绝过期保存", async ({
  page,
}) => {
  const frame = await priceDashboard(page);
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
  await frame(8);
  await input.fill("100");
  revision = "v3";
  await page.clock.fastForward(8100);
  await expect(dialog).toContainText("其他成员已改价");
  await expect(input).toHaveValue("100");
  await expect(dialog.locator("form button")).toBeDisabled();
});
for (const changed of [false, true]) {
  test(
    "断线前的价格查询晚到，恢复后重新核对，" +
      (changed ? "拒绝覆盖新版本" : "同版本解锁原草稿"),
    async ({ page }) => {
      let reads = 0,
        writes = 0;
      let releaseOld!: () => void, releaseNew!: () => void;
      const oldRead = new Promise<void>((resolve) => (releaseOld = resolve));
      const newRead = new Promise<void>((resolve) => (releaseNew = resolve));
      await page.route("**/manage/material-prices**", async (r) => {
        if (r.request().method() !== "GET") {
          writes++;
          return r.fulfill({ status: 409 });
        }
        const index = ++reads;
        if (index === 2) await oldRead;
        if (index === 3) await newRead;
        return r.fulfill({
          json: {
            revision: changed && index >= 3 ? "v2" : "v1",
            amount: changed && index >= 3 ? 120 : 98,
          },
        });
      });
      const frame = await priceDashboard(page);
      await page
        .locator(".supply:not(.ribbon)")
        .filter({ hasText: "49%" })
        .first()
        .click();
      const input = page.getByLabel("每卷价格");
      const dialog = page.getByRole("dialog");
      const save = dialog.getByRole("button", { name: "保存", exact: true });
      await expect(input).toHaveValue("98");
      await input.fill("100");
      try {
        await page.clock.fastForward(8100);
        await expect.poll(() => reads).toBe(2);
        await page.clock.fastForward(5000);
        await expect(dialog).toContainText("暂不可编辑");
        await expect(input).toBeDisabled();
        await expect(save).toBeDisabled();
        await frame(13);
        await expect(dialog).not.toContainText("暂不可编辑");
        releaseOld();
        await expect.poll(() => reads).toBe(3);
        await expect(save).toBeDisabled();
        await expect(input).toHaveValue("100");
        releaseNew();
        if (changed) {
          await expect(dialog).toContainText("其他成员已改价");
          await expect(save).toBeDisabled();
        } else {
          await expect(save).toBeEnabled();
          await expect(dialog).not.toContainText("其他成员已改价");
        }
        await expect(input).toHaveValue("100");
        expect(writes).toBe(0);
      } finally {
        releaseOld();
        releaseNew();
      }
    },
  );
}
