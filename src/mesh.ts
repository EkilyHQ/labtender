import { AccessChanged, readModel, readViews, type View } from "./viewCache";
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

export type SharedNode = {
  nodeId: string;
  name: string;
  via?: string;
  offline?: boolean;
  snapshotAt?: number;
};

export function scopedId(node: string, id: string) {
  const key = "@" + node + ":" + id;
  address(key);
  return key;
}

export type Catalog = View & { node?: SharedNode; received: number };
// Local data and each paired host render independently. A slow host cannot
// delay a fast one, and the settled result replaces that host, never appends.
export async function sharedCatalog(
  nodes: SharedNode[],
  kind: "materials" | "print-timeline?days=7",
  signal: AbortSignal,
  results: Map<string, Catalog>,
  changed: (parts: Catalog[], localFailure: boolean) => void,
  force = false,
) {
  const sources = [
    undefined,
    ...nodes.filter((n) => /^[a-f0-9]{32}$/.test(n.nodeId)),
  ];
  let invalidated = false;
  for (const [key, old] of results) {
    const node = sources.find((source) => source?.nodeId === key);
    if (key && !node) {
      results.delete(key);
      invalidated = true;
    } else if (node?.offline && !old.snapshot) {
      results.set(key, {
        ...old,
        node,
        snapshot: old.received,
        refreshing: false,
      });
      invalidated = true;
    }
  }
  let localFailure = false;
  function publish() {
    if (signal.aborted) return;
    const parts = sources.flatMap((n) => results.get(n?.nodeId ?? "") ?? []);
    changed(parts, localFailure);
  }
  if (invalidated) publish();
  await Promise.all(
    sources.map(async (node) => {
      const key = node?.nodeId ?? "";
      const url = (node ? "/manage/mesh/peer/" + key : "") + "/api/v1/" + kind;
      try {
        for await (const view of readViews(
          url,
          signal,
          !results.has(key),
          force,
        )) {
          const { data } = view;
          if (node && data.nodeId !== key) throw new AccessChanged();
          if (
            !Array.isArray(data.items) ||
            (kind === "materials"
              ? !Array.isArray(data.ribbons ?? []) ||
                [...data.items, ...(data.ribbons ?? [])].some(
                  (row) =>
                    typeof row?.id !== "string" ||
                    (node && row.nodeId && row.nodeId !== key),
                )
              : data.items.some(
                  (row: any) =>
                    typeof row?.device !== "string" ||
                    (node && !/^[A-Za-z0-9_-]{1,96}$/.test(row.device)),
                ))
          )
            throw Error();
          if (
            view.refreshing &&
            !view.snapshot &&
            !data.items.length &&
            results.has(key)
          ) {
            const previous = results.get(key)!;
            results.set(key, {
              ...previous,
              snapshot: previous.snapshot || previous.received,
              refreshing: true,
            });
            publish();
            continue;
          }
          if (data.error) {
            if (results.has(key)) throw Error();
            if (!key) localFailure = true;
          }
          const { remember, ...accepted } = view;
          const received = Date.now() / 1000;
          if (!node?.offline) remember?.();
          results.set(key, {
            ...accepted,
            node,
            received,
            snapshot: view.snapshot || (node?.offline ? received : 0),
          });
          publish();
        }
      } catch (cause) {
        if (signal.aborted) return;
        if (!key) localFailure = true;
        const old = results.get(key);
        if (old && !(cause instanceof AccessChanged))
          results.set(key, {
            ...old,
            snapshot: old.snapshot || old.received,
            refreshing: false,
          });
        else {
          results.delete(key);
          if (cause instanceof AccessChanged) readModel(url).forget();
        }
        publish();
      }
    }),
  );
}
