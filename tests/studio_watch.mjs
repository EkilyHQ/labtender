import { chromium, expect } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import readline from "node:readline";
import assert from "node:assert/strict";
const out = process.argv[2],
  dist = path.resolve("dist");
assert(fs.existsSync(path.join(dist, "index.html")));
fs.mkdirSync(out, { recursive: true });
const browser = await chromium.launch();
const page = await browser.newPage({
  viewport: { width: 1344, height: 920 },
  locale: "zh-CN",
  reducedMotion: "reduce",
  colorScheme: "light",
});
// Also catch transient empty states before the first stable render,
// including when the viewer starts without any discoverable peer.
await page.addInitScript(() => {
  window.earlyEmpty = 0;
  new MutationObserver(() => {
    if (document.body?.innerText.includes("还没有配置设备"))
      window.earlyEmpty++;
  }).observe(document, { childList: true, subtree: true });
});
let origin,
  errors = [],
  responses = [];
const nav = page.locator("#navigation"),
  entries = nav.locator("button.entry");
const navClick = (name) =>
  nav.getByRole("button", { name, exact: true }).click({ timeout: 5000 });
const search = page.getByRole("searchbox", { name: "搜索文件、设备或耗材" });
page.on("pageerror", (e) => errors.push(e.message.slice(0, 160)));
page.on("response", (r) => {
  if (r.status() >= 400)
    responses.push([new URL(r.url()).pathname, r.status()]);
});
await page.route("**/*", async (r) => {
  const u = new URL(r.request().url());
  if (u.origin !== origin || r.request().method() !== "GET") return r.abort();
  if (
    u.pathname === "/" ||
    u.pathname.startsWith("/assets/") ||
    u.pathname.endsWith(".svg")
  ) {
    const p = path.resolve(
      dist,
      "." + (u.pathname === "/" ? "/index.html" : u.pathname),
    );
    if (!p.startsWith(dist + "/") || !fs.existsSync(p)) return r.abort();
    return r.fulfill({ path: p });
  }
  if (!u.pathname.startsWith("/api/v1/") && !u.pathname.startsWith("/manage/"))
    return r.abort();
  return r.continue();
});
const check = async ({ url, stage, jobs, live, locked, shot = true }) => {
  if (url) {
    origin = url;
    await page.goto(url, { waitUntil: "domcontentloaded" });
    await expect(entries).toHaveCount(3, { timeout: 14000 });
    await page.evaluate(() => {
      window.metrics = {
        ticks: 0,
        min: 3,
        max: 3,
        zeros: 0,
        filters: 0,
        watchFilter: false,
        emptyFiles: 0,
      };
      const observe = () => {
        const v = window.metrics;
        v.ticks++;
        const n = document.querySelectorAll("#navigation button.entry").length;
        v.min = Math.min(v.min, n);
        v.max = Math.max(v.max, n);
        if (document.body.innerText.includes("还没有配置设备")) v.zeros++;
        if (v.watchFilter) {
          if (
            document.querySelector('[aria-label="搜索文件、设备或耗材"]')
              ?.value !== "plate"
          )
            v.filters++;
          if (
            !document
              .querySelector(".file-browser")
              ?.innerText.toLowerCase()
              .includes("plate")
          )
            v.emptyFiles++;
        }
      };
      new MutationObserver(observe).observe(document.body, {
        childList: true,
        subtree: true,
      });
      setInterval(observe, 65);
    });
  }
  await expect(entries).toHaveCount(3);
  if (live != null)
    await expect(nav.locator("button.entry:not(.offline)")).toHaveCount(live, {
      timeout: 11000,
    });
  if (
    stage === "before" ||
    stage === "offline" ||
    stage === "takeover" ||
    stage === "updated"
  ) {
    if (stage === "takeover" || stage === "updated") {
      await expect(search).toHaveValue("plate");
      await expect(page.locator(".file-browser")).toContainText(/plate/i);
      await page.evaluate(() => (window.metrics.watchFilter = false));
    }
    await navClick("任务中心");
    await expect(page.locator(".task-center .job")).toHaveCount(jobs, {
      timeout: 12000,
    });
    await expect(page.locator(".task-center .plan")).toHaveCount(3);
    await expect(page.locator(".task-center")).not.toContainText("核对原队列");
    await expect(nav.getByText(/发送待核对/)).toHaveCount(locked ? 1 : 0);
    await expect(
      page.locator(".task-center").getByText(/发送结果待核对/),
    ).toHaveCount(locked ? 1 : 0);
    if (shot)
      await page.screenshot({ path: path.join(out, stage + "-queue.png") });
    await navClick("耗材库");
    await expect(page.locator("button.supply")).toHaveCount(2, {
      timeout: 10000,
    });
    if (shot)
      await page.screenshot({ path: path.join(out, stage + "-rolls.png") });
    await navClick("文件");
    await search.fill("plate", { timeout: 8000 });
    await expect(page.locator(".file-browser")).toContainText(/plate/i, {
      timeout: 10000,
    });
    await page.evaluate(() => (window.metrics.watchFilter = true));
  } else {
    await expect(search).toHaveValue("plate");
    await expect(page.locator(".file-browser")).toContainText(/plate/i);
  }
  if (shot)
    await page.screenshot({ path: path.join(out, stage + "-files.png") });
  const metrics = await page.evaluate(() => window.metrics);
  metrics.earlyEmpty = await page.evaluate(() => window.earlyEmpty);
  assert.equal(metrics.earlyEmpty, 0);
  assert.equal(metrics.min, 3);
  assert.equal(metrics.max, 3);
  assert.equal(metrics.zeros + metrics.filters + metrics.emptyFiles, 0);
  assert.deepEqual(errors, []);
  return {
    stage,
    metrics,
    live: await nav.locator("button.entry:not(.offline)").count(),
    errors,
    responses: responses.splice(0, 8),
  };
};
try {
  for await (const line of readline.createInterface({ input: process.stdin })) {
    if (line === "stop") break;
    try {
      console.log(JSON.stringify(await check(JSON.parse(line))));
    } catch (e) {
      await page
        .screenshot({ path: path.join(out, "failed.png") })
        .catch(() => {});
      console.log(
        JSON.stringify({
          error: e.message.slice(0, 480),
          metrics: await page.evaluate(() => window.metrics),
          errors,
          responses: responses.slice(-5),
        }),
      );
    }
  }
} finally {
  await browser.close();
}
