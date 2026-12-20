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
  localOnly?: boolean;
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
  managedMember?: boolean;
  syncAge?: number;
  automatic?: boolean;
  via?: string;
  path?: string[];
  slicer?: boolean;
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
  tailscaleProxy?: "Surge" | null;
  enabled: boolean;
  ready: boolean;
  mismatch: boolean;
  peers: SharedHost[];
};
export type Host = {
  tailHint?: string;
  automatic?: boolean;
  via?: string;
  path?: string[];
  transport?: Transport;
  slicer?: boolean;
  id: string;
  name: string;
  local: boolean;
  online: boolean;
  platform: string;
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

// The map shows the selected device path. Network availability is separate.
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
  // A studio connected through one common hub has the same shape when
  // viewed from a leaf. Move the hub, never the local badge or ownership.
  const bridges = hosts.filter((h) => h.via);
  const viewer = hosts[0];
  const hub = hosts.find((h) => h.id === bridges[0]?.via);
  const star =
    hub &&
    !hub.via &&
    hosts.every((h) => h === viewer || h === hub || h.via === hub.id);
  if (star && !compact) {
    hosts = [
      hub,
      { ...viewer, transport: hub.transport },
      ...hosts.filter((h) => h !== hub && h !== viewer),
    ];
  }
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
  // Keep the actual parent at each hop. A segment's colour describes that
  // pair's transport, even when the viewer itself has no Tailscale interface.
  if (bridges.length && (compact || !star)) {
    const children = new Map<string, Host[]>();
    for (const h of hosts.slice(1)) {
      const owner = h.via || local.id;
      if (!children.has(owner)) children.set(owner, []);
      children.get(owner)!.push(h);
    }
    const spans = new Map<string, number>();
    let maxDepth = 1;
    function measure(h: Host, depth: number): number {
      maxDepth = Math.max(maxDepth, depth + (h.devices.length ? 1 : 0));
      let size = h.devices.length * 117;
      for (const child of children.get(h.id) ?? [])
        size += measure(child, depth + 1);
      size = Math.max(size, 160);
      spans.set(h.id, size);
      return size;
    }
    const heightNeeded = Math.max(height, measure(local, 0) + 24);
    if (compact) {
      let cy = 43;
      const indent = Math.max(9, Math.min(28, (width - 192) / maxDepth));
      const visit = (h: Host, x: number, parent?: Vertex) => {
        const root = vertex(h, x, cy, width - x + 12);
        vertices.push(root);
        if (parent)
          connect(parent, root, !h.online, h.transport === "tailscale");
        for (const d of h.devices) {
          cy += 71;
          const leaf = vertex(h, x + 28, cy, width - x - 18, d, "right");
          vertices.push(leaf);
          connect(root, leaf, !h.online || !d.online || d.enabled === false);
        }
        cy += 85;
        // Keep labels legible even in the longest supported chain.
        for (const child of children.get(h.id) ?? [])
          visit(child, x + indent, root);
      };
      visit(local, 34);
      return { vertices, wires, height: cy - 39, compact, width };
    }
    const canvas = Math.max(width, (maxDepth + 1) * 186);
    const step = canvas / (maxDepth + 1);
    function placeTree(h: Host, depth: number, top: number, parent?: Vertex) {
      const span = spans.get(h.id)!;
      const x = (depth + 0.5) * step;
      const root = vertex(h, x, top + span / 2 - 22, Math.min(196, step - 14));
      vertices.push(root);
      if (parent) connect(parent, root, !h.online, h.transport === "tailscale");
      const links = children.get(h.id) ?? [];
      let cursor = links.length
        ? top
        : top + (span - 117 * h.devices.length) / 2;
      for (const d of h.devices) {
        const leaf = vertex(
          h,
          x + step,
          cursor + 36.5,
          Math.min(200, step - 10),
          d,
        );
        vertices.push(leaf);
        connect(root, leaf, !h.online || !d.online || d.enabled === false);
        cursor += 117;
      }
      for (const child of links) {
        placeTree(child, depth + 1, cursor, root);
        cursor += spans.get(child.id)!;
      }
    }
    placeTree(local, 0, (heightNeeded - spans.get(local.id)!) / 2);
    return { vertices, wires, height: heightNeeded, compact, width: canvas };
  }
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
    return { vertices, wires, height: cy - 44, compact, width };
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
    const edge = h === local ? 1 : -1;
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
      ? h === local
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
  return { vertices, wires, height: contentHeight, compact, width };
}
