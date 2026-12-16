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
  alsoLocal?: string;
  duplicate?: boolean;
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
  plugins?: HostPlugin[];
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

export type HostPlugin = {
  id: string;
  name: string;
  version: string;
  capability: string;
  installed: boolean;
  enabled: boolean;
  available: boolean;
  busy: boolean;
  error?: boolean;
};
export type Transport = "lan" | "tailscale" | null;
export function transportName(value?: Transport) {
  if (value === "lan") return "局域网直连";
  return value === null ? "未连接" : "Tailscale";
}
export type SharedHost = {
  transport?: Transport;
  capabilities?: {
    id: string;
    name: string;
    capability: string;
    busy: boolean;
  }[];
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
  lan?: boolean;
  lanEnabled?: boolean;
  tailscale?: boolean;
  enabled: boolean;
  ready: boolean;
  mismatch: boolean;
  peers: SharedHost[];
};
export type Host = {
  transport?: Transport;
  slicer?: boolean;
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
  direct: boolean;
};

// A direct peer is a child of this host. Only actual overlay routes use the relay.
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
  const nearby = hosts
    .slice(1)
    .filter((h) => h.transport === "lan" || h.transport === null);
  const overlay = hosts
    .slice(1)
    .filter((h) => h.transport !== "lan" && h.transport !== null);
  const others = [...nearby, ...overlay];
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
    wires.push({
      path,
      from: start.id,
      to: end.id,
      down,
      vpn,
      direct: !vpn && end.type === "host" && end.host.transport === "lan",
    });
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
    function branch(h: Host, x: number, parent?: Vertex) {
      const root = vertex(h, x, cy, width - x - 8);
      vertices.push(root);
      if (parent) {
        const vpn = parent.type === "relay";
        connect(parent, root, (vpn && !ready) || !h.online, vpn);
      }
      for (const d of h.devices) {
        cy += 71;
        const leaf = vertex(h, x + 36, cy, width - x - 44, d, "right");
        vertices.push(leaf);
        connect(root, leaf, !h.online || !d.online || d.enabled === false);
      }
      cy += 88;
      return root;
    }
    if (nearby.length) {
      const origin = branch(local, 34);
      for (const h of nearby) branch(h, 68, origin);
      if (tail && overlay.length) {
        const via = relay(68, cy);
        vertices.push(via);
        connect(origin, via, !ready, true);
        cy += 78;
        for (const h of overlay) branch(h, 102, via);
      }
    } else {
      const via = tail ? relay(34, cy) : undefined;
      if (via) {
        vertices.push(via);
        cy += 78;
      }
      for (const h of hosts) branch(h, via ? 68 : 38, via);
    }
    return { vertices, wires, height: cy - 44, compact };
  }
  // Leave a clear lane for each group, even for asymmetric studios.
  const step = paired ? 112 : 99;
  const span = (h: Host) => Math.max(155, h.devices.length * step + 12);
  const gap = nearby.length && overlay.length ? 62 : 0;
  const othersHeight = others.reduce((n, h) => n + span(h), gap);
  const contentHeight = Math.max(height, span(local) + 18, othersHeight + 18);
  const mid = contentHeight / 2;
  const labelOffset = paired || !local.devices.length ? 21 : 0;
  const relayY = nearby.length
    ? mid + (nearby.reduce((n, h) => n + span(h), 0) + gap) / 2
    : mid;
  const via =
    tail && (!nearby.length || overlay.length)
      ? relay(paired ? width * 0.5 : width * 0.15, relayY - labelOffset)
      : null;
  if (via) vertices.push(via);
  function place(h: Host, center: number): Vertex {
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
    if (h !== local && nearby.includes(h))
      connect(origin, root, !h.online || !local.online);
    else if (via) connect(via, root, !ready || !h.online, true);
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
    return root;
  }
  const origin = place(local, mid);
  let top = (contentHeight - othersHeight) / 2;
  for (const h of others) {
    if (h === overlay[0]) top += gap;
    place(h, top + span(h) / 2);
    top += span(h);
  }
  return { vertices, wires, height: contentHeight, compact };
}
