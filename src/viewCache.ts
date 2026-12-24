import { readEvent } from "./studioHealth";

// Keep data for navigation inside one document. Never persist dashboard data
// in web storage, reuse an API response for actions or cache arbitrary URLs.
export type Sync = {
  denied?: boolean;
  missingReports?: number;
  oldest?: number;
  snapshots?: number;
  refreshing?: number;
  pending?: string[];
};

// The dashboard stream carries opaque IDs of in-flight reads. Release the
// browser's limited HTTP connections between short, progressive responses.
// Never replay a mutation or reuse a response across an access change.
const progress = new EventTarget();
export function updatePending(ids: string[] = []) {
  progress.dispatchEvent(new CustomEvent("update", { detail: new Set(ids) }));
}
export function waitForProgress(pending: string[], signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    signal.throwIfAborted();
    const timer = window.setTimeout(finish, 4000);
    function check(event: Event) {
      const active = (event as CustomEvent<Set<string>>).detail;
      if (pending.some((id) => !active.has(id))) finish();
    }
    function finish() {
      clearTimeout(timer);
      progress.removeEventListener("update", check);
      signal.removeEventListener("abort", finish);
      if (signal.aborted) reject(signal.reason);
      else resolve();
    }
    progress.addEventListener("update", check);
    signal.addEventListener("abort", finish, { once: true });
  });
}
// Wall clocks can move backwards. A browser's monotonic clock can also
// pause during system sleep. Neither should extend a freshness window.
export function timeMark() {
  return { wall: Date.now(), tick: performance.now() };
}
export type TimeMark = ReturnType<typeof timeMark>;
export function elapsedMs(start: TimeMark, end = timeMark()) {
  return Math.max(0, end.tick - start.tick, end.wall - start.wall);
}
type Entry = { text: string; saved: TimeMark };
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
      if (elapsedMs(entry.saved) > 1800_000) {
        drop(id);
        return;
      }
      cache.delete(id);
      cache.set(id, entry);
      return { data: JSON.parse(entry.text), at: entry.saved.wall / 1000 };
    },
    remember(data: unknown) {
      if (epoch !== generation || !scope) return;
      const text = JSON.stringify(data);
      drop(id);
      if (text.length > limit / 2) return;
      cache.set(id, { text, saved: timeMark() });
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
// Retry only a read whose first response was interrupted by a route change.
// Never apply this to writes, denials, identity errors or invalid content.
async function readView(
  url: string,
  mode: string,
  signal: AbortSignal,
  model: ReturnType<typeof readModel>,
  onRetry?: () => void,
) {
  const bounded = AbortSignal.any([signal, AbortSignal.timeout(35000)]);
  for (let attempt = 0; ; attempt++) {
    bounded.throwIfAborted();
    if (!model.current()) throw new AccessChanged();
    if (attempt) onRetry?.();
    try {
      const response = await fetch(url, {
        signal: bounded,
        cache: "no-store",
        headers: { "X-Lab-View": mode },
      });
      bounded.throwIfAborted();
      if (!model.current()) throw new AccessChanged();
      if (response.ok) {
        if (attempt && response.status !== 204) readEvent(url, "重试后恢复");
        return response;
      }
      readEvent(url, "读取失败 · HTTP " + response.status);
      if (attempt || ![408, 502, 503, 504].includes(response.status))
        return response;
      void response.body?.cancel().catch(() => {});
    } catch (error) {
      if (bounded.aborted || !model.current()) throw error;
      readEvent(url, "读取中断");
      if (attempt || !(error instanceof TypeError)) throw error;
    }
    await new Promise<void>((resolve) => window.setTimeout(resolve, 450));
  }
}

export async function* readViews(
  url: string,
  signal: AbortSignal,
  restore: boolean,
  force = false,
  { onInitialRetry, memoryOnly }: {
    onInitialRetry?: () => void;
    memoryOnly?: boolean;
  } = {},
): AsyncGenerator<View> {
  const model = readModel(url);
  const cached = restore && (!force || memoryOnly) && model.previous();
  if (cached)
    yield {
      data: cached.data,
      snapshot: cached.at,
      refreshing: !memoryOnly,
      memory: true,
    };
  if (memoryOnly) return;
  // Older dashboards have no progress hints and settle in one more GET.
  // Current dashboards return each available host without waiting for all.
  const started = timeMark();
  let mode = force ? "refresh" : "first";
  while (!signal.aborted) {
    if (!model.current()) throw new AccessChanged();
    const response = await readView(
      url,
      mode,
      signal,
      model,
      mode === "first" || mode === "refresh" ? onInitialRetry : undefined,
    );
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
    if (response.status === 204 && response.headers.get("X-Lab-View-Missing") === "1") {
      // An optional peer went away during the request. The per-source
      // fallback retains earlier observations with their original age.
      readEvent(url, "该来源没有已保存的记录");
      throw Error("Missing snapshot");
    }
    const data = await response.json();
    if (signal.aborted) return;
    if (!model.current()) throw new AccessChanged();
    const snapshot = Number(response.headers.get("X-Lab-Snapshot") || 0);
    if (!Number.isFinite(snapshot) || snapshot < 0) throw Error();
    const refreshing = response.headers.get("X-Lab-Refreshing") === "1";
    if (data.sync?.denied) model.forget();
    if (!refreshing) {
      if (snapshot || data.sync?.snapshots) readEvent(url, "使用上次同步记录");
      else if (data.partial || data.unavailable || data.incomplete)
        readEvent(url, "部分来源未返回完整记录");
    }
    const complete =
      !data.sync?.denied &&
      !data.sync?.missingReports &&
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
    if (!refreshing || mode === "settle") break;
    const id = response.headers.get("X-Lab-Pending");
    const pending = id ? [id] : data.sync?.pending;
    if (!Array.isArray(pending) || !pending.length) mode = "settle";
    else {
      if (elapsedMs(started) > 45000) throw Error();
      if (mode === "progress") await waitForProgress(pending, signal);
      mode = "progress";
    }
  }
}
export class AccessChanged extends Error {}
