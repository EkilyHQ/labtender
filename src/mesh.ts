// The owning node is part of the UI key, never part of the printer's native ID.
// A malformed remote key must not fall through to a similarly named local device.
export function address(device: string) {
  if (!device.startsWith("@")) return { base: "", id: device, node: "" };
  const match = /^@([0-9a-f]{32}):([A-Za-z0-9_-]{1,96})$/.exec(device);
  if (!match) throw Error("无效的节点设备");
  return {
    base: "/manage/mesh/peer/" + match[1],
    id: match[2],
    node: match[1],
  };
}

export function route(device: string, path: string) {
  return address(device).base + path;
}

export function deviceUrl(device: string) {
  const { base, id } = address(device);
  return base + "/api/v1/devices/" + encodeURIComponent(id);
}

export type SharedNode = { nodeId: string; name: string };

export function scopedId(node: string, id: string) {
  const key = "@" + node + ":" + id;
  address(key);
  return key;
}

export function sharedCatalog(
  nodes: SharedNode[],
  kind: "materials" | "print-timeline?days=7",
  signal: AbortSignal,
) {
  return Promise.all(
    nodes.map(async (node) => {
      try {
        if (!/^[a-f0-9]{32}$/.test(node.nodeId)) return;
        const result = await fetch(
          "/manage/mesh/peer/" + node.nodeId + "/api/v1/" + kind,
          {
            cache: "no-store",
            signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
          },
        );
        if (!result.ok) return;
        const data = await result.json();
        if (data.nodeId !== node.nodeId || !Array.isArray(data.items)) return;
        return { node, data };
      } catch {
        return;
      }
    }),
  );
}
