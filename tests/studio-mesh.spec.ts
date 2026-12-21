import { expect, test } from "@playwright/test";
import { notebook, pi, studioFixture } from "./studio-fixture";

test("a Mac sees two hosts through its paired Pi, including a host with no printers", async ({
  page,
}) => {
  const { map } = await studioFixture(page);
  await expect(map.locator(".scope")).toHaveText("4 台主机 4 台设备");
  await expect(map.locator(".map-host")).toHaveCount(4);
  await expect(map.locator(".map-leaf")).toHaveCount(4);
  await expect(map.locator("path.vpn:not(.down)")).toHaveCount(1);
  await expect(map.locator("path.direct:not(.down)")).toHaveCount(2);
  await expect(page.locator(".empty-hint")).toHaveCount(0);
  await expect(
    map.locator(".map-host").filter({ hasText: "Mac" }),
  ).toContainText("本机");
  await expect(
    map.locator(".map-host").filter({ hasText: "小娜" }),
  ).toContainText("切片");
  await map.locator(".map-host").filter({ hasText: "ThinkPad" }).click();
  const panel = page.getByRole("dialog", { name: "主机详情" });
  await expect(panel).toContainText("暂无共享设备");
  await expect(panel.locator(".route button")).toHaveText([
    "Mac",
    "树莓派 3",
    "ThinkPad",
  ]);
  await expect(panel.locator(".route .leg")).toHaveText([
    "局域网",
    "Tailscale",
  ]);
  await expect(panel.getByRole("button", { name: "编辑名称" })).toHaveCount(0);
  await panel.locator(".route button").nth(1).click();
  await expect(panel.locator(".heading h2")).toHaveText("树莓派 3");
  await expect(panel.locator(".route")).toHaveCount(0);
  await expect(panel.locator(".peer-device")).toHaveCount(4);
  await page.keyboard.press("Escape");
  await map.locator(".tail-status").click();
  if (process.env.PHASE) await panel.screenshot({path:"artifacts/local-qa/surge/"+process.env.PHASE+".png"});
  await expect(panel).toContainText("已检测到 Surge 代理");
  await expect(panel.locator(".proxy-note")).toHaveText("已检测到 Surge");
  await expect(panel).not.toContainText("开启对等节点访问");
  await expect(panel.locator(".indirect")).toHaveCount(2);
  await expect(panel.locator(".indirect").filter({hasText:"ThinkPad"})).toContainText("经 树莓派 3");
  await expect(panel.locator(".indirect button")).toHaveCount(0);
  await expect(panel).not.toContainText("虚拟网地址");
});

test("a verified direct Surge path is distinct from detection", async ({page}) => {
  const {map} = await studioFixture(page, {lanOnly:true, surgeRoute:true});
  await expect(map.locator(".tail-status")).toHaveText("Surge 已连接");
  await expect(map.locator("path.vpn").first()).toHaveCSS("stroke-width", /.+/);
  await expect(map.locator("path.vpn")).toHaveCount(1);
  if (process.env.PHASE) await map.screenshot({path:"artifacts/local-qa/surge/connected.png"});
});
test("Tailscale status stays separate from the path on a LAN", async ({
  page,
}) => {
  for (const native of [false, true]) {
    const { map } = await studioFixture(page, { lanOnly: true, native });
    await expect(map.locator(".tail-status")).toHaveText(
      native ? "Tailscale 已连接" : "已检测到 Surge",
    );
    await expect(map.locator(".map-relay")).toHaveCount(0);
    await expect(map.locator("path.vpn")).toHaveCount(0);
    await expect(map.locator("path.direct")).toHaveCount(1);
    await expect(map.locator(".map-host .also-tail")).toHaveCount(1);
    await page.unrouteAll();
  }
});

test("relay device is addressed by owner for queue, history and speed, including a repeated native ID", async ({
  page,
}) => {
  const target = "/manage/mesh/peer/" + notebook;
  const edits: { path: string; body: unknown }[] = [];
  await page.route("**/manage/mesh/peer/**", (r) => {
    const path = new URL(r.request().url()).pathname;
    if (r.request().method() === "POST")
      edits.push({ path, body: r.request().postDataJSON() });
    if (path.endsWith("/manage/speed"))
      return r.fulfill({ status: 202, json: { pending: true } });
    if (path.endsWith("/manage/reprint/queue"))
      return r.fulfill({ json: { revision: 3, items: [] } });
    if (path.endsWith("/api/v1/print-history"))
      return r.fulfill({ json: { items: [], more: false } });
    return r.fulfill({ status: 404, json: {} });
  });
  const { map, requests } = await studioFixture(page, {
    extra: true,
    controls: true,
  });
  await expect(map.locator(".map-leaf")).toHaveCount(5);
  await map.locator(".map-leaf").filter({ hasText: "南区 A1" }).click();
  const detail = page.getByRole("dialog", { name: "设备详情" });
  await expect(detail).toContainText("ThinkPad · 打印中 · 63%");
  await detail.getByRole("button", { name: "查看设备" }).click();
  await expect(page.locator(".printer-head h1")).toContainText("ThinkPad");
  await expect(page.getByRole("button", { name: "新建任务" })).toBeVisible();
  await expect
    .poll(() => requests.includes(target + "/api/v1/print-history"))
    .toBeTruthy();
  const list = page.getByRole("region", { name: "打印队列" });
  await list.getByLabel("上移第 2 项").click();
  await expect
    .poll(() => edits[0])
    .toEqual({
      path: target + "/manage/reprint/queue",
      body: { device: "a1", entry: 2, position: 0, revision: 2 },
    });
  await page.getByRole("slider", { name: "打印速度" }).press("ArrowRight");
  await expect
    .poll(() => edits[1])
    .toMatchObject({
      path: target + "/manage/speed",
      body: { id: "a1", level: 3 },
    });
  expect(edits).toHaveLength(2);
  expect(
    requests.filter((p) =>
      p.startsWith("/manage/mesh/peer/" + pi + "/manage/"),
    ),
  ).toEqual([]);
});

test("an offline indirect host cannot open a live action", async ({ page }) => {
  const { map } = await studioFixture(page, { extra: true, offline: true });
  await map.getByRole("searchbox").fill("南区");
  await map.locator(".map-row.choice").click();
  const detail = page.getByRole("dialog", { name: "设备详情" });
  await expect(detail).toContainText("主机离线");
  await expect(detail).toContainText("上次路径");
  await expect(detail.getByRole("button", { name: "查看设备" })).toHaveCount(0);
});

test("three hops remain visible and searchable on a small phone, dark theme and desktop", async ({
  page,
}) => {
  const { map } = await studioFixture(page, { deep: true, extra: true });
  await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
  for (const width of [1268, 390, 320]) {
    await page.setViewportSize({ width, height: 880 });
    await expect(map.locator(".map-host")).toHaveCount(4);
    await expect(map.locator(".map-leaf")).toHaveCount(5);
    await expect(map.locator(".wires path.direct")).toHaveCount(2);
    await expect(map.locator(".wires path.vpn")).toHaveCount(1);
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
      .toBe(width);
    await map.locator(".map-leaf").filter({ hasText: "南区 A1" }).click();
    const route = page.getByRole("dialog").locator(".route");
    await expect(route.locator("button")).toHaveText([
      "Mac",
      "树莓派 3",
      "小娜",
      "ThinkPad",
    ]);
    expect(
      await route.evaluate((el) => el.scrollWidth <= el.clientWidth),
    ).toBeTruthy();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "关闭", exact: true })
      .click();
    const search = map.getByRole("searchbox");
    await search.fill("ThinkPad");
    await expect(map.locator(".group-title")).toHaveCount(1);
    await expect(map.locator(".map-row.choice")).toHaveText(/南区 A1/);
    await search.fill("");
    await expect(map.locator(".board")).toBeVisible();
  }
});

test("automatic peer and relayed peer keep separate routes without pairing controls", async ({page}) => {
  const {map} = await studioFixture(page, {automatic:true});
  await expect(map.locator(".map-host").filter({hasText:"小娜"})).toContainText("自动直连");
  await map.locator(".tail-status").click();
  const rows = page.locator(".mesh .indirect");
  await expect(rows.filter({hasText:"小娜"})).toContainText("自动直连");
  await expect(rows.filter({hasText:"ThinkPad"})).toContainText("经 树莓派 3");
  await expect(rows.locator("button")).toHaveCount(0);
});

test("shared printer retains each route through disconnect and reconnect", async ({page})=>{
 const mesh={down:false}
 const writes:string[]=[]
 page.on("request",r=>{if(r.method()!=="GET" && !r.url().endsWith("/manage/discover"))writes.push(r.url())})
 const {map}=await studioFixture(page,{mesh,extra:true})
 const printer=map.locator(".map-leaf").filter({hasText:"Bambu Lab A1"})
 await expect(map.locator(".map-leaf")).toHaveCount(4)
 await expect(printer).toContainText("2 / 2")
 await expect(map.locator(".wires path")).toHaveCount(9)
 await map.getByText("本机路径",{exact:true}).click()
 await expect(map.locator(".wires path")).toHaveCount(8)
 await map.getByText("全貌",{exact:true}).click()
 await printer.hover()
 await expect(map.locator(".wires path.hot")).toHaveCount(4)
 const position=await printer.getAttribute("style")
 await printer.click()
 const alt=page.getByRole("button",{name:"经ThinkPad查看设备"})
 await expect(alt).toBeEnabled()
 mesh.down=true
 await expect(alt).toBeDisabled({timeout:8500})
 await expect(printer).toContainText("1 / 2")
 await expect(page.getByRole("button",{name:"经树莓派 3查看设备"})).toBeEnabled()
 mesh.down=false
 await expect(alt).toBeEnabled({timeout:8500})
 expect(await printer.getAttribute("style")).toBe(position)
 await alt.click()
 await expect(page).toHaveURL(new RegExp(notebook))
 expect(writes).toEqual([])
})

test("line hover describes the actual hop and clears on exit",async({page})=>{
 const {map}=await studioFixture(page,{extra:true,mesh:{down:false}})
 for(const [selector,text] of [[".vpn","Tailscale · 中转段"],[".direct:not(.relay)","局域网直连"],[".down","未连接"]]){
 const target=map.locator(".wires path"+selector).first()
 const point=await target.evaluate((node:SVGPathElement)=>{
 const p=node.getPointAtLength(node.getTotalLength()*.38).matrixTransform(node.getScreenCTM()!)
 return [p.x,p.y]
 })
 await page.mouse.move(point[0],point[1])
 await expect(page.locator(".link-tip")).toContainText(text)
 await page.mouse.move(0,0)
 await expect(page.locator(".link-tip")).toHaveCount(0)
 }
})
