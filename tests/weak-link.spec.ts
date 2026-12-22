import {test, expect} from "@playwright/test";
import {pi} from "./studio-fixture";
import fs from "node:fs";
test("interrupted relay displays read-only snapshots",async({page})=>{
  const folder="artifacts/local-qa/weak/";
  const before=!!process.env.WEAK_BASELINE;
  if(before) await page.route(/\/(assets\/[^?]+)?$/,r=>{
    const path=folder+"before/"+(new URL(r.request().url()).pathname.slice(1)||"index.html");
    return fs.existsSync(path)?r.fulfill({path}):r.continue();
  });
  await page.route("**/api/v1/overview",async r=>{
    const data=await (await r.fetch()).json();
    data.devices=data.devices.slice(0,2).map((d:any,i:number)=>({...d,id:"@"+pi+":"+d.id,meshHost:"树莓派 3",nativeName:d.name,meshNode:pi,meshOnline:false,online:false,state:"OFFLINE",progress:i?52:31,lastState:"RUNNING",meshQuality:{age:56,slow:true,reconnecting:true,delay:2,gaps:1}}));
    await r.fulfill({json:data});
  });
  await page.addInitScript(()=>Object.assign(window,{EventSource:class{}}));
  await page.goto("/");
  const meta=page.locator(".entry-meta");
  if (before) await expect(meta.first()).toContainText("主机离线");
  else {
    await expect(meta.first()).toContainText("待更新");
    await expect(meta.first()).toContainText("更新于");
    await expect(page.locator("aside")).not.toContainText(/重连|主机离线|树莓派 3/);
  }
  if(before||process.env.WEAK_GALLERY) await page.locator("aside").first().screenshot({path:folder+(before?"old":"new")+".png",timeout:4000});
});
