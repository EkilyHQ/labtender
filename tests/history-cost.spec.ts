import {test,expect} from "@playwright/test";
for(const width of [1360,390])test("history cost "+width,async({page})=>{
  await page.setViewportSize({width,height:950});
  await page.route("**/api/v1/access",r=>r.fulfill({json:{manage:true}}));
  await page.route("**/manage/history-links/costs?*",r=>{
    const ids=new URL(r.request().url()).searchParams.get("ids")!.split(",");
    return r.fulfill({json:{[ids[0]]:{amount:0.19,partial:false}}});
  });
  await page.goto("/#a1");
  const row=page.locator(".past").first();
  if(process.env.PHASE!=="old")await expect(row).toContainText("约 ¥0.19");
  const dir="artifacts/local-qa/deploy-0304/cost/"+process.env.PHASE+width;
  await row.screenshot({path:dir+"row.png"});
  await row.locator(".history-line").click();
  if(process.env.PHASE!=="old")await expect(page.getByRole("dialog")).toContainText("耗材成本估算");
  await page.getByRole("dialog").screenshot({path:dir+"detail.png"});
});
