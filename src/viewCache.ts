// Keep data for navigation inside one document. Never persist dashboard data
// in web storage, reuse an API response for actions or cache arbitrary URLs.
export type Sync = {
  denied?: boolean;
  oldest?: number;
  snapshots?: number;
  refreshing?: number;
};
type Entry = { text: string; at: number };
const cache = new Map<string, Entry>();
const limit = 4 * 1024 * 1024; // UTF-16 code units, at most 8 MiB
let size = 0,
  scope = "",
  generation = 0;
export function setViewScope(next: string) {
  if (scope === next) return;
  // On initial load access and the overview can arrive in either order.
  // There is no previous document scope to invalidate until both are known.
  if (scope) clearViews();
  scope = next;
}
export function clearViews() {
  generation++;
  cache.clear();
  size = 0;
}
function drop(id: string) {
  size -= cache.get(id)?.text.length ?? 0;
  cache.delete(id);
}
export function readModel(id: string) {
  const epoch = generation;
  return {
    current: () => generation === epoch,
    previous() {
      const entry = cache.get(id);
      if (!entry || generation !== epoch) return;
      const age = Date.now() / 1000 - entry.at;
      if (age < 0 || age > 1800) {
        drop(id);
        return;
      }
      cache.delete(id);
      cache.set(id, entry);
      return { data: JSON.parse(entry.text), at: entry.at };
    },
    remember(data: unknown, at = Date.now() / 1000) {
      if (epoch !== generation || !scope) return;
      const text = JSON.stringify(data);
      drop(id);
      if (text.length > limit / 2) return;
      cache.set(id, { text, at });
      size += text.length;
      while (size > limit || cache.size > 48) drop(cache.keys().next().value!);
    },
    forget() {
      if (epoch === generation) drop(id);
    },
  };
}
export function syncText(sync?: Sync) {
  const stamp = sync?.oldest;
  const date = stamp
    ? new Date(stamp * 1000).toLocaleString("zh-CN", {
        month: "numeric",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        hourCycle: "h23",
      })
    : "";
  return [
    date
      ? (sync?.snapshots && sync.snapshots > 1 ? "最早快照 " : "只读快照 ") +
        date
      : "",
    sync?.refreshing ? "后台更新中" : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

export type View = {
  data: any;
  snapshot: number;
  refreshing: boolean;
  memory: boolean;
  // The consumer validates node identity and payload shape before accepting.
  remember?: () => void;
};
export async function* readViews(
  url: string,
  signal: AbortSignal,
  restore: boolean,
  force = false,
): AsyncGenerator<View> {
  const model = readModel(url);
  const cached = restore && !force && model.previous();
  if (cached)
    yield {
      data: cached.data,
      snapshot: cached.at,
      refreshing: true,
      memory: true,
    };
  // Old nodes answer once. Only the dashboard requests a second response,
  // and only when the server has a refresh in progress for this resource.
  for (const mode of [force ? "refresh" : "first", "settle"]) {
    const response = await fetch(url, {
      signal: AbortSignal.any([signal, AbortSignal.timeout(35000)]),
      cache: "no-store",
      headers: { "X-Lab-View": mode },
    });
    if (signal.aborted) return;
    if (!model.current()) throw new AccessChanged();
    if (!response.ok) {
      if ([401, 403, 404].includes(response.status)) {
        if (
          response.status === 404 ||
          response.headers.get("X-Lab-View-Denied") === "1"
        )
          model.forget();
        else clearViews();
        throw new AccessChanged();
      }
      throw Error();
    }
    const data = await response.json();
    if (signal.aborted) return;
    if (!model.current()) throw new AccessChanged();
    const snapshot = Number(response.headers.get("X-Lab-Snapshot") || 0);
    if (!Number.isFinite(snapshot) || snapshot < 0) throw Error();
    const refreshing = response.headers.get("X-Lab-Refreshing") === "1";
    if (data.sync?.denied) model.forget();
    const complete =
      !data.sync?.denied &&
      !data.error &&
      !data.partial &&
      !snapshot &&
      !refreshing &&
      !data.sync?.snapshots &&
      !data.unavailable &&
      !data.incomplete;
    yield {
      data,
      snapshot,
      refreshing,
      memory: false,
      remember: complete ? () => model.remember(data) : undefined,
    };
    if (!refreshing) break;
  }
}
export class AccessChanged extends Error {}
