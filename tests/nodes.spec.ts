import { test, expect } from "@playwright/test";
test("local node editing and responsive details", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 780 });
  await page.goto("/#settings");
  await page.getByRole("tab", { name: "节点管理" }).click();
  const choice = page.locator(".node-choice");
  await expect(choice).toHaveCount(1);
  await choice.click();
  await expect(page.locator(".resources")).toBeVisible();
  await expect(page.getByText("局域网地址")).toBeVisible();
  const id = await page.locator(".details .id").innerText();
  await page.getByText("编辑名称").click();
  await page.getByLabel("地点名称").fill("东区实验室");
  await page.getByLabel("节点名称").fill("打印区节点");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.locator(".identity h2")).toHaveText("打印区节点");
  expect(await page.evaluate(() => document.body.scrollWidth)).toBe(320);
  await page.getByRole("button", { name: "节点列表" }).click();
  await expect(choice).toBeFocused();
  await page.reload();
  await page.getByRole("tab", { name: "节点管理" }).click();
  await expect(choice).toContainText("东区实验室");
  await choice.click();
  await expect(page.locator(".details .id")).toHaveText(id);
});
test("remote node is read only, outage labels stale metrics", async ({
  page,
}) => {
  let offline = false;
  await page.route("**/manage/nodes", async (r) => {
    if (offline) return r.fulfill({ status: 503 });
    const [local] = await (await r.fetch()).json();
    return r.fulfill({
      json: [
        local,
        {
          ...local,
          nodeId: "remote",
          name: "远端节点",
          local: false,
          role: "secondary",
          online: false,
        },
      ],
    });
  });
  await page.goto("/#settings");
  await page.getByRole("tab", { name: "节点管理" }).click();
  await page.getByRole("button", { name: /远端节点/ }).click();
  await expect(page.locator(".state")).toHaveText("离线");
  await expect(page.getByText("编辑名称")).toHaveCount(0);
  await expect(page.getByText("主机名")).toHaveCount(0);
  offline = true;
  await expect(page.locator(".nodes .state")).toHaveText("连接中断", {
    timeout: 7000,
  });
  await expect(page.locator(".resources")).toBeVisible();
  offline = false;
  await page.getByRole("button", { name: "重试", exact: true }).click();
  await expect(page.locator(".state")).toHaveText("离线");
});
test("SSH administration serves local details", async ({ page }) => {
  await page.goto("http://127.0.0.1:18185/");
  await page.getByRole("tab", { name: "节点管理" }).click();
  await expect(page.getByText("编辑名称")).toBeVisible();
});
