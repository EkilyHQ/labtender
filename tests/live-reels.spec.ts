import { test, expect } from "@playwright/test";
import { liveReel } from "../src/liveReels";
test("live tray changes, candidates, nozzle and disconnect", () => {
  const f = { id: 1, type: "PLA", color: "abcdef" };
  const t = {
    label: "AMS 1 · 1",
    type: "pla",
    color: "ABCDEFFF",
    remaining: 0,
    status: "loaded",
    active: false,
    nozzle: 1,
  };
  const device = { online: true, meshOnline: true, materials: [t] };
  const read = (n?: number, rows = [f]) =>
    liveReel(f, rows, device, (id) => (id === 1 ? n : 1));
  expect(read().label).toContain("余量 0%");
  device.materials.push({ ...t, label: "外置 2", nozzle: 2, remaining: -1 });
  expect(read().label).toContain("候选");
  device.materials[1].active = true;
  expect(read().label).toContain("正在使用");
  expect(read().label).toContain("外置 2");
  expect(read().label).toContain("余量未知");
  expect(read(1).active).toBe(false);
  expect(read(2, [f, { ...f, id: 2 }]).active).toBe(true);
  device.materials[1].color = "000000FF";
  expect(read().active).toBe(false);
  device.meshOnline = false;
  expect(read().label).toContain("离线");
});
test("hovered dot follows telemetry without reopening the job", async ({
  page,
}) => {
  const data = await (await page.request.get("/api/v1/overview")).json();
  const p = data.devices.find((x: any) => x.id === "a1");
  const tray = {
    label: "AMS 1 · 2",
    status: "loaded",
    type: "PLA",
    color: "BB4422FF",
    remaining: 34,
    active: true,
  };
  Object.assign(p, { online: true, state: "RUNNING", materials: [tray] });
  await page.addInitScript(() =>
    Object.assign(window, {
      EventSource: class {
        constructor() {
          (window as any).stream = this;
        }
      },
    }),
  );
  await page.route("**/api/v1/overview", (r) => r.fulfill({ json: data }));
  await page.route("**/job/*/timeline", (r) =>
    r.fulfill({
      json: {
        filaments: [{ id: 1, type: "PLA", colorName: "砖红", color: "BB4422" }],
      },
    }),
  );
  await page.goto("/#a1");
  await page.locator(".reel").hover();
  const tip = page.locator(".palette [role=tooltip]");
  await expect(tip).toContainText("正在使用");
  await expect(tip).toContainText("34%");
  tray.label = "AMS 1 · 3";
  tray.remaining = 75;
  data.timestamp++;
  await page.evaluate(
    (x) => (window as any).stream.onmessage({ data: JSON.stringify(x) }),
    data,
  );
  await expect(tip).toContainText("AMS 1 · 3");
  await expect(tip).toContainText("75%");
});
