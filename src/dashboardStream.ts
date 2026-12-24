import { onBeforeUnmount } from "vue";
import type { Device } from "./devices";
import { elapsedMs, timeMark, type TimeMark, updatePending } from "./viewCache";

type Status = {
  devices: Device[];
  timestamp: number;
  sampleAge?: number;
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

type Sample = {
  timestamp: number;
  scope?: string;
  received: TimeMark;
  age: number;
};
function ageOf(sample: Sample, now = timeMark()) {
  return sample.age + elapsedMs(sample.received, now);
}

export function watchDashboard<T extends Status>(handlers: {
  apply: (value: T, clockReset?: boolean) => void;
  disconnected: () => void;
  denied: () => void;
  checkAccess: () => void;
}) {
  let stream: EventSource | undefined;
  let checking: AbortController | undefined;
  let sample: Sample | undefined;
  let reference: Sample | undefined;
  let pending: Sample | undefined;
  let retryAt = 0,
    misses = 0;
  let lastStream: TimeMark | undefined;
  let restartAt = 0,
    suspended = false;
  let expiry = 0,
    expired = true;
  function expire() {
    if (expired || suspended) return;
    expired = true;
    handlers.disconnected();
  }

  function expireAfter(left: number) {
    clearTimeout(expiry);
    if (left <= 0) expire();
    else expiry = window.setTimeout(expire, left);
  }
  function accept(
    value: T,
    delivery: { read?: boolean; elapsed: number; seconds?: number },
  ) {
    const { read, elapsed, seconds } = delivery;
    const now = timeMark();
    const previousAge = sample ? ageOf(sample, now) : 0;
    if (previousAge >= FRESH_FOR) expire();
    const measured = elapsed + (seconds ?? 0) * 1000;
    if (
      (seconds !== undefined && (!Number.isFinite(seconds) || seconds < 0)) ||
      measured >= FRESH_FOR
    ) {
      if (read) pending = undefined;
      if (sample && value.timestamp >= sample.timestamp) expire();
      throw Error("Stale dashboard sample");
    }
    if (value.timestamp === sample?.timestamp) {
      if (read) pending = undefined;
      if (value.viewScope !== sample.scope || expired) return false;
      if (seconds !== undefined && measured > previousAge) {
        sample = reference = { ...sample, received: now, age: measured };
        expireAfter(FRESH_FOR - measured);
      }
      // An ordered status message can correct a result (e.g. a late cancel)
      // within one sample. It never extends freshness or reopens a stale UI.
      if (!read) handlers.apply(value);
      return false;
    }
    // Compare elapsed times, never the absolute wall clocks of two hosts.
    // A buffered frame can use only what remains of its original 12 seconds.
    // Use a fixed reference during a backlog so rounding differences between
    // the browser clocks don't accumulate over hours of small intervals.
    const lag = reference
      ? ageOf(reference, now) - (value.timestamp - reference.timestamp) * 1000
      : 0;
    const backwards = sample && value.timestamp < sample.timestamp;
    const next: Sample = {
      timestamp: value.timestamp,
      scope: value.viewScope,
      received: now,
      age: measured,
    };
    let clockReset = false;
    if (!read) {
      if (backwards || Math.abs(lag) >= FRESH_FOR)
        throw Error("Dashboard clock needs a fresh read");
      next.age = Math.max(measured, lag);
    } else if (backwards || (seconds === undefined && lag >= FRESH_FOR)) {
      // A lone old response could be reordered. Only two independent,
      // advancing reads in the same scope can establish a new reference.
      // Older hosts without a sample-age header need this after sleep too.
      if (
        !pending ||
        pending.scope !== next.scope ||
        next.timestamp < pending.timestamp
      ) {
        pending = next;
        return false;
      }
      if (next.timestamp === pending.timestamp) return false;
      const delay =
        ageOf(pending, now) - (next.timestamp - pending.timestamp) * 1000;
      if (Math.abs(delay) >= FRESH_FOR) {
        pending = next;
        return false;
      }
      next.age = Math.max(next.age, delay);
      clockReset = true;
    } else if (seconds === undefined) {
      next.age = Math.max(next.age, lag);
    }
    sample = next;
    if (clockReset || next.age === measured) reference = next;
    pending = undefined;
    if (clockReset) connect(); // Discard queued packets from the old timeline.
    // Anchor the editing cutoff to the last new sample. The read fallback
    // polls on an independent cadence and can run almost two seconds later.
    expired = false;
    expireAfter(FRESH_FOR - next.age);
    retryAt = misses = 0;
    handlers.apply(value, clockReset);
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
    let opening: TimeMark | undefined = timeMark();
    const source = (stream = new EventSource("/api/v1/events?delta=1"));
    restartAt = performance.now() + 15000;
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
        // Bound initial transit time once per connection. Later frames use
        // observed clock progress, not the age of the whole connection.
        const elapsed =
          opening && value.sampleAge !== undefined ? elapsedMs(opening) : 0;
        opening = undefined;
        if (accept(value, { elapsed, seconds: value.sampleAge }))
          lastStream = timeMark();
      } catch {
        // No delta is useful until a new full frame. Do not wait for a
        // browser auto-reconnect when the transport itself is still open.
        stop();
        restartAt = performance.now() + 1000;
        void check();
      }
    };
    source.onerror = () => {
      if (stream !== source) return;
      opening = timeMark();
      if (!sample || ageOf(sample) > 4000) void check();
    };
  }
  async function check() {
    if (
      checking ||
      suspended ||
      (document.hidden && sample) ||
      performance.now() < retryAt
    )
      return;
    const request = (checking = new AbortController());
    const basis = sample,
      started = timeMark();
    const signal = AbortSignal.any([request.signal, AbortSignal.timeout(8000)]);
    try {
      const response = await fetch("/api/v1/overview", {
        cache: "no-store",
        signal,
      });
      if (checking !== request) return;
      if (response.status === 401 || response.status === 403) {
        stop();
        sample = reference = pending = lastStream = undefined;
        clearTimeout(expiry);
        expired = true;
        handlers.denied();
      }
      if (!response.ok) throw Error();
      const value = valid<T>(await response.json());
      // Never let an in-flight read override a newer stream update. Revocation
      // above still takes effect even if a sample arrived during this request.
      if (checking !== request || basis !== sample || signal.aborted) return;
      const elapsed = elapsedMs(started);
      if (elapsed >= 8000) throw Error("Late dashboard read");
      const raw = response.headers.get("X-Lab-Sample-Age");
      const seconds = raw === null ? undefined : Number(raw.trim() || NaN);
      accept(value, { read: true, elapsed, seconds });
    } catch {
      if (checking === request && !sample) handlers.disconnected();
    } finally {
      if (checking === request) {
        checking = undefined;
        if (pending) retryAt = performance.now() + 1000;
        else if (!sample || ageOf(sample) > 6000)
          retryAt = performance.now() + 1000 * 2 ** Math.min(5, ++misses);
      }
    }
  }
  function tick() {
    if (suspended || (document.hidden && sample)) return;
    const now = timeMark();
    const age = sample && ageOf(sample, now);
    if (age !== undefined && age >= FRESH_FOR) expire();
    if (
      now.tick >= restartAt &&
      (!stream || !lastStream || elapsedMs(lastStream, now) > 14000)
    )
      connect();
    // Bridge short stream outages with reads before the 12 s control cutoff.
    if (pending || age === undefined || age >= 6000) void check();
  }
  function resume() {
    if (document.hidden) return;
    suspended = false;
    if (sample && !expired) expireAfter(FRESH_FOR - ageOf(sample));
    retryAt = misses = 0;
    if (!stream || !lastStream || elapsedMs(lastStream) > 6000) {
      checking?.abort();
      checking = undefined;
      connect();
      handlers.checkAccess();
      tick();
    }
  }
  function suspend() {
    suspended = true;
    pending = undefined;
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
    if (!sample) void check();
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
