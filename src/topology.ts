// Map IDs are only stable within their owning host. Keep raw device IDs
// separate until opening a real dashboard route.
export type MappedDevice = {
  id: string;
  name: string;
  kind?: string;
  openFrame?: boolean;
  online: boolean;
  host?: string;
  enabled?: boolean;
  confirmAddress?: boolean;
  displayOnly?: boolean;
};

export type NodeInfo = {
  nodeId: string;
  name: string;
  locationName: string;
  studioName: string;
  role: string;
  local: boolean;
  online: boolean;
  updated: number;
  version: string;
  revision?: string;
  hardware: {
    model: string | null;
    os: string | null;
    arch: string | null;
    cores: number | null;
  };
  system: {
    uptime: number;
    cpu: number;
    temperature: number | null;
    ram: number;
    memoryUsedMB: number;
    memoryAvailableMB: number;
    memoryMB: number;
    disk: number;
    diskUsedGB: number;
    diskFreeGB: number;
    diskGB: number;
  };
  devices: {
    configured: number;
    online: number;
    offline: number;
    issues: number;
    disabled: number;
  };
  sharing?: Sharing;
  sync?: SyncStatus;
  software?: {
    phase:
      "checking" | "available" | "idle" | "waiting" | "preparing" | "switching";
    supported: boolean;
    checked: number;
    auto: boolean;
    latest: string | null;
    failed: boolean;
  };
  tailscale: string | null;
  network?: {
    hostname: string;
    lan: string[];
    tailscale: string[];
    dashboardUrl?: string;
  };
};

export type Receipt = {
  phase:
    | "pending"
    | "syncing"
    | "verifying"
    | "current"
    | "offline"
    | "space"
    | "error"
    | "unsupported"
    | "disabled";
  lastSync?: number;
  versions?: number;
  recoverable?: boolean;
  damaged?: boolean;
  done?: number;
  available?: number;
  required?: number;
  total?: number;
  size?: number;
  files?: number;
  photos?: number;
  private?: boolean;
  version?: string;
};
export type SyncStatus = {
  files?: number;
  size?: number;
  private?: boolean;
  photos?: number;
  version?: string;
  sampled?: number;
  unavailable?: boolean;
  used?: number | null;
  limit?: number;
  copies?: (Receipt & { name: string; node: string })[];
};

export type SharedHost = {
  support?: "available" | "unsupported" | "unavailable";
  detail?: NodeInfo;
  copy?: Receipt;
  name: string;
  node: string;
  online: boolean;
  connected: boolean;
  changed: boolean;
  requesting: boolean;
  devices?: MappedDevice[];
};
export type Sharing = {
  enabled: boolean;
  ready: boolean;
  mismatch: boolean;
  peers: SharedHost[];
};
export type Host = {
  id: string;
  name: string;
  local: boolean;
  online: boolean;
  platform: "pi" | "pc" | "server";
  location: string;
  address?: string;
  hostname?: string;
  state: string;
  devices: MappedDevice[];
};
export function deviceStatus(d: MappedDevice, ownerOnline = true) {
  if (d.enabled === false) return "停用";
  if (!ownerOnline) return "主机离线";
  return d.online ? "在线" : d.confirmAddress ? "待确认" : "离线";
}
export function peerStatus(
  peer: SharedHost,
  mismatch: boolean,
  ready: boolean,
) {
  if (peer.changed || mismatch) return "身份有变";
  if (!ready) return "离线";
  if (peer.connected) return "已连接";
  if (!peer.online) return "离线";
  return peer.requesting ? "连接中" : "等对方确认";
}

type Point = { x: number; y: number };
export type Vertex = Point & {
  id: string;
  host: Host;
  device?: MappedDevice;
  type: "host" | "relay" | "leaf";
  side?: "left" | "right";
  width: number;
};
export type Wire = {
  path: string;
  from: string;
  to: string;
  down: boolean;
  vpn: boolean;
};

// Layout is a tree of ownership. Tailscale links hosts only, never devices.
export function layout(
  hosts: Host[],
  width: number,
  height: number,
  tail: boolean,
  ready: boolean,
) {
  const vertices: Vertex[] = [];
  const wires: Wire[] = [];
  const compact = width < 710;
  const local = hosts[0];
  const others = hosts.slice(1);
  const paired = others.length > 0;
  const vertex = (
    host: Host,
    x: number,
    y: number,
    size: number,
    device?: MappedDevice,
    side?: Vertex["side"],
  ): Vertex => ({
    host,
    device,
    x,
    y,
    side,
    width: size,
    type: device ? "leaf" : "host",
    id: device ? JSON.stringify([host.id, device.id]) : host.id,
  });
  const lastBranch = new Map<string, number>();
  function connect(start: Vertex, end: Vertex, down: boolean, vpn = false) {
    const offset = (end.x - start.x) * 0.53;
    // Branches share a single trunk on narrow screens. Never paint a dashed
    // disconnected link on top of an earlier solid one.
    const branchY = lastBranch.get(start.id) ?? start.y;
    if (compact) lastBranch.set(start.id, end.y - 12);
    const path = compact
      ? `M ${start.x} ${branchY} V ${end.y - 12} q 0 12 12 12 H ${end.x}`
      : `M ${start.x} ${start.y} C ${start.x + offset} ${start.y} ${end.x - offset} ${end.y} ${end.x} ${end.y}`;
    wires.push({ path, from: start.id, to: end.id, down, vpn });
  }
  const relay = (x: number, y: number): Vertex => ({
    id: "tailscale",
    host: local,
    x,
    y,
    width: compact ? width - x - 12 : 118,
    type: "relay",
  });
  if (compact) {
    let cy = 43;
    const via = tail ? relay(34, cy) : null;
    if (via) {
      vertices.push(via);
      cy += 78;
    }
    for (const h of hosts) {
      const x = via ? 68 : 38;
      const root = vertex(h, x, cy, width - x - 14);
      vertices.push(root);
      if (via) connect(via, root, !ready || !h.online, true);
      for (const d of h.devices) {
        cy += 71;
        const leaf = vertex(h, x + 42, cy, width - x - 56, d, "right");
        vertices.push(leaf);
        connect(root, leaf, !h.online || !d.online || d.enabled === false);
      }
      cy += 88;
    }
    return { vertices, wires, height: cy - 44, compact };
  }
  // Leave a clear lane for each group, even for asymmetric studios.
  const step = paired ? 112 : 99;
  const span = (h: Host) => Math.max(155, h.devices.length * step + 12);
  const othersHeight = others.reduce((n, h) => n + span(h), 0);
  const contentHeight = Math.max(height, span(local) + 18, othersHeight + 18);
  const mid = contentHeight / 2;
  const labelOffset = paired || !local.devices.length ? 21 : 0;
  const via = tail
    ? relay(paired ? width * 0.5 : width * 0.15, mid - labelOffset)
    : null;
  if (via) vertices.push(via);
  function place(h: Host, center: number) {
    const edge = h.local ? 1 : -1;
    const x = paired
      ? width * (0.5 + edge * 0.178)
      : width *
        (tail
          ? h.devices.length
            ? 0.41
            : 0.68
          : h.devices.length
            ? 0.265
            : 0.5);
    const root = vertex(
      h,
      x,
      center - labelOffset,
      paired ? Math.min(width * 0.206, 175) : 202,
    );
    vertices.push(root);
    if (via) connect(via, root, !ready || !h.online, true);
    const limit = paired
      ? Math.min(width * 0.209, 197)
      : Math.min(width * 0.32, 292);
    const xLeaf = paired
      ? h.local
        ? width - limit / 2 - 10
        : limit / 2 + 10
      : width * 0.675;
    h.devices.forEach((d, i) => {
      const y =
        center + (i - (h.devices.length - 1) / 2) * step - (paired ? 21 : 0);
      const leaf = vertex(h, xLeaf, y, limit, d, paired ? undefined : "right");
      vertices.push(leaf);
      connect(root, leaf, !h.online || !d.online || d.enabled === false);
    });
  }
  place(local, mid);
  let top = (contentHeight - othersHeight) / 2;
  for (const h of others) {
    place(h, top + span(h) / 2);
    top += span(h);
  }
  return { vertices, wires, height: contentHeight, compact };
}
