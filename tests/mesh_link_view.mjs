// Optional Chromium observer for mesh_link_drill.py. Only the disposable
// viewer on loopback may provide assets, API responses or event streams.
import { chromium } from "@playwright/test";
import { createInterface } from "node:readline";
import { join } from "node:path";
import { writeFile } from "node:fs/promises";
import assert from "node:assert/strict";

const [url, out, count] = process.argv.slice(2);
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/);
const browser = await chromium.launch();
const errors = [];
const phases = createInterface({ input: process.stdin });
const snapshots = {};
try {
  const open = async (width, height, label) => {
    const page = await browser.newPage({
      viewport: { width, height }, locale: "zh-CN", colorScheme: "light",
      reducedMotion: "reduce", serviceWorkers: "block",
    });
    page.on("pageerror", (error) => errors.push(String(error)));
    await page.route("**/*", (route) =>
      new URL(route.request().url()).origin === url
        ? route.continue()
        : route.abort());
    await page.goto(url + "/#type/3d", { waitUntil: "domcontentloaded" });
    await page.locator(".printer-card").first().waitFor({ timeout: 6500 }).catch(async (error) => {
      console.error(label, errors, await page.locator("body").innerText());
      throw error;
    });
    await page.evaluate(() => document.fonts.ready);
    return { page, label };
  };
  const screens = await Promise.all([open(1180, 740, "desktop"), open(390, 844, "phone")]);
  for await (const stage of phases) {
    assert.match(stage, /^[a-zA-Z0-9-]+$/);
    const results = await Promise.all(screens.map(async ({page, label}) => {
      const cards = page.locator(".printer-card");
      assert.equal(await cards.count(), Number(count));
      const snapshot = await page.evaluate(() => ({
        card: Array.from(document.querySelectorAll(".printer-card"), el => el.innerText).join("\n"),
        summary: document.querySelector(".row.title .summary")?.innerText,
        width: document.documentElement.scrollWidth,
        viewport: innerWidth,
      }));
      assert.ok(snapshot.width <= snapshot.viewport + 1);
      if (stage === "browserStalled" || stage === "browserDown") {
        assert.match(snapshot.card, /待更新/);
        assert.match(snapshot.card, /上次状态 · 打印中 \d+%/);
        assert.doesNotMatch(snapshot.card, /预计|只读/);
      }
      if (stage === "returnBrowser") {
        assert.doesNotMatch(snapshot.card, /待更新|上次状态/);
        const progress = (sample) => Number(sample.card.match(/(\d+)%/)[1]);
        assert.ok(progress(snapshot) > progress(snapshots.browserDown[label]));
      }
      await page.screenshot({ path: join(out, stage + "-" + label + ".png"), animations: "disabled" });
      return [label, snapshot];
    }));
    snapshots[stage] = Object.fromEntries(results);
    await writeFile(join(out, "rendered.json"), JSON.stringify(snapshots, null, 2));
    console.log(stage, JSON.stringify(snapshots[stage].desktop.card));
  }
  assert.ok(snapshots.warmup);
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
