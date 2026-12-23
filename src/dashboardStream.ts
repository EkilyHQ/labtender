import { onBeforeUnmount } from "vue";
import type { Device } from "./devices";
import { updatePending } from "./viewCache";

type Status = {
  devices: Device[];
  timestamp: number;
  viewPending?: string[];
  viewScope?: string;
};
const FRESH_FOR = 12000;
type Packet<T> = {
  seq: number;
  full?: T;
  changes?: Partial<T>;
  removed?: (keyof T)[];
  rows?: [number, Partial<Device>, (keyof Device)[]][];
};

function valid<T extends Status>(value: T) {
  if (!Number.isFinite(value.timestamp) || !Array.isArray(value.devices))
    throw Error("Invalid dashboard frame");
  return value;
}

// Keep the wire baseline separate from the rendered model. In particular,
// a newly acknowledged queue revision must never become a delta baseline.
function decoder<T extends Status>() {
  let base: T | undefined;
  let expected = 0;
  return (text: string) => {
    const packet: Packet<T> | T = JSON.parse(text);
    if (!("seq" in packet)) return valid(packet);
    if (!Number.isSafeInteger(packet.seq)) throw Error("Invalid sequence");
    if (packet.full) base = valid(packet.full);
    else {
      if (
        !base ||
        packet.seq !== expected ||
        !packet.changes ||
        !packet.removed
      )
        throw Error("Missing dashboard frame");
      const next = { ...base, ...packet.changes };
      for (const field of packet.removed) delete next[field];
      if (next.viewScope !== base.viewScope) throw Error("Scope changed");
      if (packet.rows) {
        next.devices = base.devices.slice();
        for (const [i, changes, removed] of packet.rows) {
          if (!Number.isInteger(i) || !next.devices[i])
            throw Error("Unknown device");
          const row = { ...next.devices[i], ...changes };
          for (const field of removed) delete row[field];
          if (row.id !== base.devices[i].id) throw Error("Device changed");
          next.devices[i] = row;
        }
      }
      base = valid(next);
    }
    expected = packet.seq + 1;
    return {
      ...base,
      devices: base.devices.map((row) => ({
        ...row,
        connections: row.connections?.map((connection) => ({ ...connection })),
      })),
    };
  };
}

export function watchDashboard<T extends Status>(handlers: {
  apply: (value: T) => void;
  disconnected: () => void;
  denied: () => void;
  checkAccess: () => void;
}) {
  let stream: EventSource | undefined;
  let checking: AbortController | undefined;
  let received = 0,
    timestamp = -Infinity,
    retryAt = 0,
    misses = 0;
  let scope: string | undefined;
  let bestOffset = Infinity;
  let lastStream = 0,
    restartAt = 0,
    suspended = false;
  let expiry = 0,
    expired = true;
  function expire() {
    if (expired || suspended) return;
    expired = true;
    handlers.disconnected();
  }

  function accept(value: T, fromStream = false) {
    if (value.timestamp < timestamp) return false;
    if (value.timestamp === timestamp) {
      // An ordered status message can correct a result (e.g. a late cancel)
      // within one sample. It never extends freshness or reopens a stale UI.
      if (
        fromStream &&
        value.viewScope === scope &&
        !expired &&
        Date.now() - received < FRESH_FOR
      )
        handlers.apply(value);
      return false;
    }
    const now = Date.now();
    // An ordered backlog can be many seconds behind the live feed. Compare
    // elapsed time on each clock, not the absolute time on different hosts.
    // A fresh overview request establishes a new reference after clock changes.
    const offset = now - value.timestamp * 1000;
    if (fromStream && received && offset - bestOffset > FRESH_FOR) {
      if (now - received >= FRESH_FOR) expire();
      throw Error("Delayed dashboard frame");
    }
    bestOffset = fromStream && received ? Math.min(bestOffset, offset) : offset;
    timestamp = value.timestamp;
    scope = value.viewScope;
    received = now;
    // Anchor the editing cutoff to the last new sample. The read fallback
    // polls on an independent cadence and can run almost two seconds later.
    expired = false;
    clearTimeout(expiry);
    expiry = window.setTimeout(expire, FRESH_FOR);
    retryAt = misses = 0;
    handlers.apply(value);
    updatePending(value.viewPending);
    return true;
  }
  function stop() {
    stream?.close?.();
    stream = undefined;
  }
  function connect() {
    stop();
    if (suspended) return;
    const read = decoder<T>();
    const source = (stream = new EventSource("/api/v1/events?delta=1"));
    restartAt = Date.now() + 15000;
    source.addEventListener?.("views", (event) => {
      if (stream !== source) return;
      try {
        const ids = JSON.parse((event as MessageEvent).data);
        if (Array.isArray(ids) && ids.every((id) => typeof id === "string"))
          updatePending(ids);
      } catch {
        // The next sample or the bounded read fallback will catch up.
      }
    });
    source.onmessage = (event) => {
      if (stream !== source) return;
      try {
        const value = read(event.data);
        if (accept(value, true)) lastStream = Date.now();
      } catch {
        // No delta is useful until a new full frame. Do not wait for a
        // browser auto-reconnect when the transport itself is still open.
        stop();
        restartAt = Date.now() + 1000;
        void check();
      }
    };
    source.onerror = () => {
      if (stream === source && (!received || Date.now() - received > 4000))
        void check();
    };
  }
  async function check() {
    if (
      checking ||
      suspended ||
      (document.hidden && received) ||
      Date.now() < retryAt
    )
      return;
    const request = (checking = new AbortController());
    try {
      const response = await fetch("/api/v1/overview", {
        cache: "no-store",
        signal: AbortSignal.any([request.signal, AbortSignal.timeout(8000)]),
      });
      if (checking !== request) return;
      if (response.status === 401 || response.status === 403) {
        stop();
        received = lastStream = 0;
        clearTimeout(expiry);
        expired = true;
        timestamp = -Infinity;
        handlers.denied();
      }
      if (!response.ok) throw Error();
      const value = valid<T>(await response.json());
      if (checking === request) accept(value);
    } catch {
      if (checking === request && !received) handlers.disconnected();
    } finally {
      if (checking === request) {
        checking = undefined;
        if (!received || Date.now() - received > 6000)
          retryAt = Date.now() + 1000 * 2 ** Math.min(5, ++misses);
      }
    }
  }
  function tick() {
    if (suspended || (document.hidden && received)) return;
    const now = Date.now();
    if (received && now - received >= FRESH_FOR) expire();
    if (now >= restartAt && (!stream || now - lastStream > 14000)) connect();
    // Bridge short stream outages with reads before the 12 s control cutoff.
    if (!received || now - received >= 6000) void check();
  }
  function resume() {
    if (document.hidden) return;
    suspended = false;
    if (received && !expired) {
      const left = FRESH_FOR - (Date.now() - received);
      clearTimeout(expiry);
      if (left <= 0 || left > FRESH_FOR) expire();
      else expiry = window.setTimeout(expire, left);
    }
    retryAt = misses = 0;
    if (!stream || Date.now() - lastStream > 6000) {
      checking?.abort();
      checking = undefined;
      connect();
      handlers.checkAccess();
      tick();
    }
  }
  function suspend() {
    suspended = true;
    clearTimeout(expiry);
    stop();
    checking?.abort();
    checking = undefined;
  }
  function show(event: PageTransitionEvent) {
    if (event.persisted) resume();
  }
  connect();
  const first = window.setTimeout(() => {
    if (!received) void check();
  }, 350);
  const timer = window.setInterval(tick, 2000);
  document.addEventListener("visibilitychange", resume);
  window.addEventListener("online", resume);
  window.addEventListener("pagehide", suspend);
  window.addEventListener("pageshow", show);
  onBeforeUnmount(() => {
    suspend();
    clearInterval(timer);
    clearTimeout(first);
    document.removeEventListener("visibilitychange", resume);
    window.removeEventListener("online", resume);
    window.removeEventListener("pagehide", suspend);
    window.removeEventListener("pageshow", show);
  });
}
