import { type Page } from "@playwright/test";

export const node = "e".repeat(32);
const alpha = "a".repeat(32);
const base = {
  cpu: 17,
  memory: 9800,
  capabilities: ["slice", "filament-analysis", "bed-train"],
  available: 734,
  scores: { version: 1, single: 898, multi: 905, ai: 850 },
  localOnly: false,
  current: null,
  reason: "",
  today: 12,
  reused: 1,
  warning: false,
  tasks: [],
};
const job = {
  capability: "filament-analysis",
  phase: "analyzing",
  running: true,
  waiting: 18,
  worker: "Mac",
  count: 1,
  progress: 64,
  reasons: [],
  estimate: {
    queue: 18,
    upload: 1,
    compute: 9,
    download: 0.5,
    total: 28.5,
    samples: 12,
  },
};
export function center() {
  return {
    limits: { maxCpu: 85, minMemory: 128, minDisk: 600, offload: true },
    editable: true,
    hosts: [
      {
        node: alpha,
        name: "树莓派 3",
        status: "online",
        transport: "local",
        summary: {
          ...base,
          cpu: 12,
          memory: 537,
          capabilities: ["filament-analysis"],
          available: 0,
          localOnly: true,
          reason: "只分析本机归档",
          scores: { version: 1, single: 56, multi: 74, ai: 40 },
          today: 31,
          reused: 6,
          tasks: [
            job,
            {
              ...job,
              capability: "bed-train",
              worker: "",
              phase: "waiting",
              running: false,
              progress: 0,
              estimate: null,
              waiting: 1380,
              reasons: [
                "树莓派 3 · 需要工作站级主机",
                "Mac · 主机忙碌",
                "工作站 · 可用内存不足 4096 MiB",
              ],
              minimum: 500,
              relaxIn: 2220,
              nextMinimum: 300,
            },
          ],
        },
      },
      {
        node,
        name: "Mac",
        status: "online",
        transport: "lan",
        summary: { ...base, current: "filament-analysis", available: 0 },
      },
      {
        node: "c".repeat(32),
        name: "工作站",
        status: "online",
        transport: "lan",
        summary: {
          ...base,
          capabilities: ["slice", "filament-analysis", "bed-train"],
          memory: 3144,
          today: 3,
        },
      },
      {
        node: "d".repeat(32),
        name: "ThinkPad",
        status: "offline",
        transport: null,
      },
    ],
  };
}

export async function fixture(page: Page, model = center()) {
  await page.addInitScript(() =>
    Object.assign(window, { EventSource: class {} }),
  );
  await page.route("**/api/v1/access", (r) =>
    r.fulfill({ json: { manage: true } }),
  );
  await page.route("**/api/v1/overview", async (r) => {
    const data = await (await r.fetch()).json();
    data.demo = false;
    for (const d of data.devices) if (d.id === "a1") d.canReprint = true;
    await r.fulfill({ json: data });
  });
  await page.route("**/api/v1/devices/*/live", (r) => r.abort());
  await page.route("**/manage/nodes", async (r) => {
    const [host] = await (await r.fetch()).json();
    await r.fulfill({
      json: [
        {
          ...host,
          nodeId: alpha,
          name: model.hosts[0].name,
          sharing: {
            enabled: true,
            ready: true,
            mismatch: false,
            tailscale: true,
            peers: model.hosts.slice(1).map((h) => ({
              node: h.node,
              name: h.name,
              connected: !!h.summary,
              online: !!h.summary,
              transport: h.transport,
              requesting: true,
              changed: false,
              devices: [],
            })),
          },
        },
      ],
    });
  });
  await page.route("**/manage/compute/center", (r) =>
    r.fulfill({ json: model }),
  );
}
export const digest =
  "fb2e3bbf2a156ed74f3f2ad9ee39e0770f41e0e7d4972d53454dab956b383c0d";
export const missing = {
  record: 27,
  revision: "f".repeat(64),
  printer: "Bambu Lab A1",
  task: "收纳盒底座.gcode.3mf",
  first: 1797310120,
  ended: 1797313720,
  model: "A1",
  plate: null,
  sha256: null,
  conflict: "",
  removed: false,
  automatic: false,
  note: "",
};
export const original = {
  sha256: digest,
  name: missing.task,
  plates: [1, 2],
  size: 18549020,
  aliases: [],
};
export async function reports(page: Page) {
  const data = await (
    await page.request.get("/api/v1/studio-report?month=1&week=1")
  ).json();
  const all = data.periods.all;
  all.unlinked = 1;
  all.extra.supply = {
    tracked: 2,
    legacy: 1,
    partial: 0,
    splits: 1,
    unsplit: 0,
    inferred: 1,
    grams: 76.4,
    legacyPriced: 0,
    resolved: 76.4,
    tagged: 76.4,
    costLow: 6.65,
    costHigh: 6.88,
  };
  all.extra.materials = { PLA: 76.4 };
  all.extra.priced = 76.4;
  all.extra.cost = 6.75;
  await page.route("**/api/v1/studio-report?*", (r) =>
    r.fulfill({ json: data }),
  );
  const state = {
    rows: [missing],
    files: [original],
    peers: [{ node, name: "Mac" }],
    partial: false,
  };
  await page.route("**/manage/history-links", (r) =>
    r.fulfill({ json: state }),
  );
  await page.route("**/manage/history-links/inspect", (r) =>
    r.fulfill({ json: { ...original, token: "review", model: "A1" } }),
  );
  return { state, all };
}
export const manual = "1".repeat(24);
export const rolls = {
  [manual]: {
    label: "PLA-07",
    grams: 750,
    count: 12,
    consumed: 216.2,
    remaining: 533.8,
    low: 532.5,
    high: 535.1,
    revision: "abc",
    exceeded: false,
  },
};
export async function supplies(page: Page) {
  const green = {
    slot: 0,
    filament: 1,
    kind: "PLA",
    name: "松石绿",
    nozzle: 1,
    rgb: "00B1B7",
    profile: "PLA Basic",
    tag: "2".repeat(24),
  };
  const orange = {
    ...green,
    slot: 254,
    name: "南瓜橙",
    rgb: "FF9016",
    tag: manual,
  };
  const changes = [
    {
      seq: 1,
      matched: 1,
      manual: false,
      feed: green,
      point: { stamp: 1797310120, layer: 1, progress: 0, line: 14 },
    },
    {
      seq: 2,
      matched: 1,
      manual: true,
      transition: "refill",
      feed: orange,
      point: {
        stamp: 1797313273,
        layer: 165,
        prevProgress: 83,
        progress: 84,
        previous: 1797313270,
        prevLayer: 165,
      },
    },
  ];
  const supply = {
    record: 4,
    device: "a1",
    revision: "abc",
    tracked: true,
    finished: true,
    partial: false,
    verified: true,
    planned: [
      { filament: 1, nozzle: 1, grams: 38.2, kind: "PLA", rgb: "FFFFFF" },
    ],
    selected: [green],
    parts: [
      {
        filament: 1,
        feed: green,
        method: "timing",
        grams: 24,
        low: 23.7,
        high: 24.1,
        cost: 2.16,
        price: 90,
      },
      {
        filament: 1,
        feed: orange,
        method: "timing",
        grams: 14.2,
        low: 14.1,
        high: 14.5,
        cost: 1.42,
        price: 100,
      },
    ],
    events: changes,
    legacy: [],
    more: false,
  };
  await page.route("**/manage/roll-weights?totals=true", (r) =>
    r.fulfill({ json: { rolls } }),
  );
  await page.route("**/manage/roll-weights", (r) =>
    r.fulfill({ json: { rolls } }),
  );
  await page.route("**/manage/material-prices?spool=" + manual, (r) =>
    r.fulfill({ json: { amount: 100, revision: "price" } }),
  );
  await page.route("**/manage/history-links/4/feeds?device=a1&after=0", (r) =>
    r.fulfill({ json: supply }),
  );
  return supply;
}
