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
  sameAs?: { node: string; id: string };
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
  lastHost?: Pick<NodeInfo, "nodeId" | "hardware" | "locationName" | "name">;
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
  edges?: Link[];
  peers: SharedHost[];
};
export type Host = {
  observed?: boolean;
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
  connections?: Observation[];
  device?: MappedDevice;
  type: "host" | "leaf";
  side?: "left" | "right";
  width: number;
};
export type Wire = {
  id: string;
  relay: boolean;
  path: string;
  from: string;
  to: string;
  down: boolean;
  vpn: boolean;
  direct: boolean;
};

export type Observation = { host: Host; device: MappedDevice };
export type Link = {
  from: string;
  to: string;
  online: boolean;
  transport: Transport;
};
export function groups(hosts: Host[]) {
  const local = hosts.find((h) => h.local);
  const result = new Map<string, Observation[]>();
  for (const host of hosts)
    for (const device of host.devices) {
      const ref = device.sameAs;
      const key =
        device.alsoLocal &&
        local?.devices.some(
          (d) =>
            d.id === device.alsoLocal && (!d.kind || d.kind === device.kind),
        )
          ? [local.id, device.alsoLocal]
          : ref
            ? [ref.node, ref.id]
            : [host.id, device.id];
      const id = JSON.stringify(key);
      if (!result.has(id)) result.set(id, []);
      result.get(id)!.push({ host, device });
    }
  return result;
}
export function available(o: Observation) {
  return (
    o.host.online &&
    o.device.online &&
    o.device.enabled !== false &&
    !o.device.confirmAddress
  );
}
export function pair(a: string, b: string) {
  return JSON.stringify([a, b].sort());
}
export function layout(
  hosts: Host[],
  width: number,
  height: number,
  edges: Link[],
) {
  const compact = width < 710;
  const vertices: Vertex[] = [],
    wires: Wire[] = [];
  const local = hosts.find((h) => h.local);
  const ordered = [...hosts].sort((a, b) => a.id.localeCompare(b.id));
  const entries = [...groups(hosts)].sort(([a], [b]) => a.localeCompare(b));
  // Seed positions and springs depend on ownership only. A route change,
  // hover or heartbeat must not rearrange the workspace.
  const count = ordered.length + entries.length;
  const area = Math.sqrt(count);
  if (!compact) width = Math.max(width, area * 307);
  height = compact ? count * 86 + 20 : Math.max(height, area * 211);
  const cx = width / 2,
    cy = height / 2 - 26;
  const owners = new Map<string, Vertex>();
  for (const [i, host] of ordered.entries()) {
    const theta = (2 * Math.PI * i) / ordered.length - 0.45;
    const v: Vertex = {
      id: host.id,
      host,
      type: "host",
      width: compact ? width - 86 : 184,
      x: cx + Math.cos(theta) * width * 0.22,
      y: cy + Math.sin(theta) * height * 0.22,
    };
    owners.set(host.id, v);
    vertices.push(v);
  }
  const springs: [Vertex, Vertex][] = [];
  for (const [i, [id, connections]] of entries.entries()) {
    const { host, device } = connections.find(available) ?? connections[0];
    const parents = connections.map((o) => owners.get(o.host.id)!);
    const theta = i * 2.39996;
    const v: Vertex = {
      id,
      host,
      device,
      connections,
      type: "leaf",
      width: compact ? width - 91 : 184,
      x:
        parents.reduce((x, p) => x + p.x, 0) / parents.length +
        Math.cos(theta) * 125,
      y:
        parents.reduce((y, p) => y + p.y, 0) / parents.length +
        Math.sin(theta) * 115,
    };
    vertices.push(v);
    for (const p of parents) springs.push([p, v]);
  }
  if (compact || count > 50) {
    const owner = (v: Vertex) =>
      v.connections?.map((o) => o.host.id).sort()[0] ?? v.id;
    vertices.sort(
      (a, b) =>
        owner(a).localeCompare(owner(b)) ||
        Number(!!a.device) - Number(!!b.device),
    );
    const columns = compact ? 1 : Math.max(1, Math.floor(width / 224));
    height = Math.max(
      height,
      Math.ceil(count / columns) * (compact ? 86 : 186) + 20,
    );
    vertices.forEach((v, i) => {
      v.x = compact ? 66 : (((i % columns) + 0.5) * width) / columns;
      v.y = compact ? 52 + i * 86 : 86 + Math.floor(i / columns) * 186;
    });
  } else {
    // Elliptical spacing reserves room beneath each icon for both labels.
    const separate = (a: Vertex, b: Vertex, amount: number) => {
      const x = (b.x - a.x) / 221,
        y = (b.y - a.y) / 165;
      const r = Math.max(0.001, Math.hypot(x, y));
      const force =
        amount > 0
          ? (amount * Math.max(0, 1.24 - r)) / r
          : (amount * (r - 1.16)) / r;
      a.x -= x * 221 * force;
      b.x += x * 221 * force;
      a.y -= y * 165 * force;
      b.y += y * 165 * force;
    };
    // Keep device icons clear of potential host links even when a route
    // changes. These pairs are layout constraints only.
    const corridors = [...springs];
    const computers = [...owners.values()];
    computers.forEach((a, i) => {
      for (const b of computers.slice(0, i)) corridors.push([a, b]);
    });
    for (let step = 0; step < 100; step++) {
      const cool = 1 - step / 100;
      for (const v of vertices) {
        const pull = (v.device ? 0.009 : 0.034) * cool;
        v.x += (cx - v.x) * pull;
        v.y += (cy - v.y) * pull;
      }
      for (const [p, v] of springs) separate(p, v, -0.12 * cool);
      if (step >= 60 && count <= 24)
        for (const [a, b] of corridors) {
          const dx = b.x - a.x,
            dy = b.y - a.y,
            len = Math.hypot(dx, dy);
          if (len < 180) continue;
          for (const v of vertices) {
            if (v === a || v === b) continue;
            const x = v.x - a.x,
              y = v.y + 20 - a.y;
            const along = (x * dx + y * dy) / len;
            if (along < 60 || along > len - 60) continue;
            const offset = (y * dx - x * dy) / len;
            const push =
              Math.sign(offset || 1) *
              Math.max(0, 78 - Math.abs(offset)) *
              0.32;
            v.x -= (dy / len) * push;
            v.y += (dx / len) * push;
          }
        }
      vertices.forEach((v, i) => {
        for (let j = 0; j < i; j++) separate(v, vertices[j], 0.39);
        v.x = Math.max(104, Math.min(width - 104, v.x));
        v.y = Math.max(66, Math.min(height - 123, v.y));
      });
    }
  }
  const points = new Map(vertices.map((v) => [v.id, v]));
  const used = new Set<string>();
  function connect(
    from: string,
    to: string,
    down: boolean,
    transport?: Transport,
    relay = false,
  ) {
    const a = points.get(from),
      b = points.get(to),
      id = pair(from, to);
    if (!a || !b || from === to || used.has(id)) return;
    used.add(id);

    const lane = 5 + (wires.length % 8) * 4;

    const path = compact
      ? `M${a.x} ${a.y} H${lane} V${b.y} H${b.x}`
      : `M${a.x} ${a.y} L${b.x} ${b.y}`;
    wires.push({
      id,
      path,
      from,
      to,
      down,
      vpn: transport === "tailscale",
      direct: transport === "lan",
      relay,
    });
  }
  for (const h of ordered) {
    if (h.local || !local) continue;
    if (h.via) connect(h.via, h.id, !h.online, h.transport, true);
    else if (h.observed || h.transport || h.path?.length === 2)
      connect(local.id, h.id, !h.online || !h.transport, h.transport);
  }
  for (const e of edges) connect(e.from, e.to, !e.online, e.transport);
  for (const [id, obs] of entries)
    for (const o of obs) connect(o.host.id, id, !available(o));
  return { vertices, wires, width, height, compact };
}
