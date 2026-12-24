import type { Page } from "@playwright/test";

export const mac = "a".repeat(32),
  pi = "b".repeat(32),
  pc = "c".repeat(32),
  notebook = "d".repeat(32);
const piDevices = [
  { id: "a1", name: "Bambu Lab A1", kind: "3d", openFrame: true, online: true },
  { id: "x2d", name: "Bambu Lab X2D", kind: "3d", online: true },
  { id: "photo", name: "Princiao Smart 2 Pro", kind: "photo", online: true },
  { id: "sensor", name: "温湿度计", kind: "generic", online: false },
];
type Options = {
  mesh?: {down:boolean};
  old?: boolean;
  extra?: boolean;
  deep?: boolean;
  offline?: boolean;
  native?: boolean;
  controls?: boolean;
  lanOnly?: boolean;
  surgeRoute?: boolean;
  automatic?: boolean;
  origin?: string;
};

export async function studioFixture(page: Page, opt: Options = {}) {
  const { old, extra, deep, offline, native, lanOnly, origin = "" } = opt;
  const remote = { ...piDevices[0], name: "南区 A1", online: !offline };
  const connected = {
    connected: true,
    online: true,
    requesting: true,
    changed: false,
  };
  const proxy = !native && !old ? "Surge" : null;
  const sharing = {
    enabled: true,
    ready: true,
    mismatch: false,
    lan: true,
    lanEnabled: true,
    tailscale: !!native,
    tailscaleProxy: proxy,
    peers: [
      {
        ...connected,
        node: pi,
        name: "树莓派 3",
        transport: opt.surgeRoute ? "tailscale" : "lan",
        devices: piDevices,
      },
      ...(old || lanOnly
        ? []
        : [
            {
              ...connected,
              node: pc,
              name: "小娜",
              transport: "lan",
              automatic: opt.automatic,
              via: opt.automatic ? undefined : pi,
              path: opt.automatic ? [mac, pc] : [mac, pi, pc],
              slicer: true,
              devices: [],
            },
            {
              ...connected,
              node: notebook,
              name: "ThinkPad",
              transport: "tailscale",
              via: deep ? pc : pi,
              path: deep ? [mac, pi, pc, notebook] : [mac, pi, notebook],
              connected: !offline,
              online: !offline,
              support: "unavailable",
              devices: extra ? [remote] : [],
            },
          ]),
    ],
  };
  const requests: string[] = [];
  page.on("request", (r) => {
    if (r.url().includes("/manage/mesh/peer/") || r.method() === "POST")
      requests.push(new URL(r.url()).pathname);
  });
  await page.addInitScript(() =>
    Object.assign(window, { EventSource: class {} }),
  );
  // Load the demo templates before interception. During teardown an in-flight
  // route.fetch() can lose its route when another refresh finishes first.
  const [overviewResponse, deviceResponse, nodeResponse] = await Promise.all([
    page.request.get(origin + "/api/v1/overview", { failOnStatusCode: true }),
    page.request.get(origin + "/manage/devices", { failOnStatusCode: true }),
    page.request.get(origin + "/manage/nodes", { failOnStatusCode: true }),
  ]);
  const sample = await overviewResponse.json();
  const deviceInfo = await deviceResponse.json();
  const [info] = await nodeResponse.json();
  await page.route("**/api/v1/overview", async (route) => {
    const data = { ...sample, timestamp: Date.now() / 1000 };
    if (opt.controls) data.demo = false;
    data.sharedNodes = sharing.peers
      .filter((p) => p.connected)
      .map((p) => ({ nodeId: p.node, name: p.name }));
    data.devices = sharing.peers.flatMap((p) =>
      p.devices.map((d) => {
        const base =
          data.devices.find((row: { id: string }) => row.id === d.id) ||
          data.devices[0];
        return {
          ...base,
          ...d,
          id: "@" + p.node + ":" + d.id,
          meshNode: p.node,
          nodeId: p.node,
          nativeName: d.name,
          name: d.name + " · " + p.name,
          meshHost: p.name,
          meshOnline: p.connected,
          ...(opt.controls && p.node === notebook
            ? {
                canReprint: true,
                printQueue: {
                  revision: 2,
                  items: [
                    {
                      id: 1,
                      task: "定位板",
                      record: null,
                      plate: 1,
                      seconds: 900,
                    },
                    {
                      id: 2,
                      task: "面板",
                      plate: 1,
                      record: null,
                      seconds: 1800,
                    },
                  ],
                },
              }
            : {}),
          state: !d.online ? "OFFLINE" : d.kind === "3d" ? "RUNNING" : "IDLE",
          errors: [],
          progress:
            p.node === notebook
              ? 63
              : d.id === "a1"
                ? 43
                : d.id === "x2d"
                  ? 18
                  : null,
          minutes: d.kind === "3d" ? 82 : null,
        };
      }),
    );
    return route.fulfill({ json: data });
  });
  await page.route("**/manage/devices", (r) =>
    r.fulfill({ json: { ...deviceInfo, demo: false, devices: [] } }),
  );
  await page.route("**/manage/discover", (r) =>
    r.fulfill({ json: { devices: [], scanning: false, unavailable: [] } }),
  );
  await page.route("**/manage/nodes", (r) => {
    const here = {
      ...info,
      nodeId: mac,
      name: "Mac",
      locationName: "致远星",
      studioName: "Labtender",
      hardware: {
        ...info.hardware,
        model: "MacBook Pro",
        os: "macOS",
        arch: "arm64",
      },
      network: { hostname: "studio-mac", lan: ["192.0.2.1"], tailscale: [] },
      sharing,
      tailscale: native ? "Running" : proxy,
      plugins: [],
      devices: { configured: 0, online: 0, offline: 0, issues: 0, disabled: 0 },
    };
    const details = {
      ...here,
      nodeId: pi,
      name: "树莓派 3",
      local: false,
      network: undefined,
      sharing: undefined,
      hardware: {
        ...info.hardware,
        model: "Raspberry Pi 3 Model B",
        os: "Debian",
        arch: "arm64",
      },
      tailscale: "Running",
      devices: { configured: 4, online: 3, offline: 1, issues: 0, disabled: 0 },
    };
    return r.fulfill({
      json: [
        {
          ...here,
          sharing: {
            ...sharing,
            edges: opt.mesh ? [{from:pc,to:notebook,transport:"lan",online:true}] : [],
            peers: sharing.peers.map((p) =>
              p.node === pi ? { ...p, detail: details } : opt.mesh ? {
                ...p,
                detail: {...details, nodeId:p.node, name:p.name, hardware:{
                  model:p.node===notebook?"ThinkPad":"Desktop", os:"Windows", arch:"x64"
                }},
                devices:p.node===notebook?[{...remote, duplicate:true, sameAs:{node:pi,id:"a1"}, online:!opt.mesh.down}]:p.devices
              } : p,
            ),
          },
        },
      ],
    });
  });
  await page.route("**/manage/mesh", (r) =>
    r.fulfill({
      json: { ...sharing, key: "3".repeat(64), name: "Mac", peers: [] },
    }),
  );
  await page.goto(origin + "/#settings");
  const map = page.getByRole("region", { name: "网络拓扑图" });
  await map.locator(".map-host").filter({ hasText: "Mac" }).waitFor();
  await page.evaluate(() => document.fonts.ready);
  return { map, requests };
}
