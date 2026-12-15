// Display geometry only. Bump when toolpath.worker.ts changes its interpretation.
const PARSER = 3;
// Two XYZ endpoints per segment, at most 48 MB of Float32 coordinates.
export const MAX_COORDINATES = 2_000_000 * 6;
const MiB = 1024 ** 2;
const memory = new Map<string, Plot>();
const size = (plot: Plot) =>
  plot.points.byteLength + 8 * (plot.layers.length + plot.runs.length) + 64;

export type Plot = {
  points: Float32Array;
  layers: number[];
  runs: number[];
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
};

export function plotKey(info: {
  sha256?: string;
  plate: number;
  pathVersion?: number;
}) {
  if (
    !info.sha256 ||
    !/^[a-f0-9]{64}$/.test(info.sha256) ||
    !Number.isSafeInteger(info.plate) ||
    !Number.isSafeInteger(info.pathVersion)
  )
    return;
  return [PARSER, info.pathVersion, info.sha256, info.plate].join(":");
}

function remember(key: string, plot: Plot) {
  memory.delete(key);
  memory.set(key, plot);
  let total = 0,
    count = 0;
  for (const [id, item] of [...memory].reverse()) {
    total += size(item);
    if (total > 24 * MiB || ++count > 64) memory.delete(id);
  }
}

// Private browsing, blocked storage or quota exhaustion must not break previews.
async function database(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open("labtender-toolpaths", 1);
    req.onupgradeneeded = () =>
      req.result
        .createObjectStore("plots")
        .createIndex("age", ["saved", "bytes"]);
    req.onerror = req.onblocked = () => reject();
    req.onsuccess = () => {
      req.result.onversionchange = () => req.result.close();
      resolve(req.result);
    };
  });
}

function valid(plot: Plot | undefined): plot is Plot {
  return (
    !!plot &&
    plot.points instanceof Float32Array &&
    plot.points.length > 0 &&
    plot.points.length <= MAX_COORDINATES &&
    plot.points.length % 6 === 0 &&
    [plot.minX, plot.minY, plot.maxX, plot.maxY].every(Number.isFinite) &&
    Array.isArray(plot.runs) &&
    plot.runs.length <= 131072 &&
    plot.runs.length % 2 === 0 &&
    plot.runs[0] === 0 &&
    plot.runs.every(
      (n, i) =>
        Number.isInteger(n) &&
        (i % 2
          ? n >= -1 && n < 16
          : n % 6 === 0 &&
            n < plot.points.length &&
            (!i || n > plot.runs[i - 2])),
    ) &&
    Array.isArray(plot.layers) &&
    plot.layers.length >= 2 &&
    plot.layers[0] === 0 &&
    plot.layers.at(-1) === plot.points.length &&
    plot.layers.every(
      (v, i) =>
        Number.isSafeInteger(v) &&
        v % 6 === 0 &&
        (!i || v >= plot.layers[i - 1]),
    )
  );
}

export async function cachedPlot(key: string) {
  const hot = memory.get(key);
  if (hot) {
    remember(key, hot);
    return hot;
  }
  try {
    const db = await database();
    try {
      const plot = await new Promise<Plot | undefined>((resolve, reject) => {
        const req = db.transaction("plots").objectStore("plots").get(key);
        req.onsuccess = () => resolve(req.result?.plot);
        req.onerror = () => reject();
      });
      if (valid(plot)) {
        remember(key, plot);
        return plot;
      }
    } finally {
      db.close();
    }
  } catch {
    /* Fall through to a fresh worker. */
  }
}

export async function savePlot(key: string, plot: Plot) {
  remember(key, plot);
  const bytes = size(plot);
  if (bytes > 64 * MiB) return;
  try {
    const db = await database();
    try {
      const store = db.transaction("plots", "readwrite").objectStore("plots");
      store.put({ plot, bytes, saved: Date.now() }, key);
      // Read only the index keys, never deserialize older geometry to evict it.
      const req = store.index("age").openKeyCursor(null, "prev");
      let total = 0,
        count = 0;
      req.onsuccess = () => {
        const cursor = req.result;
        if (!cursor) return;
        total += (cursor.key as number[])[1];
        if (++count > 128 || total > 64 * MiB) store.delete(cursor.primaryKey);
        cursor.continue();
      };
    } finally {
      db.close();
    }
  } catch {
    /* In-memory cache remains usable. */
  }
}
