import { ref, type InjectionKey } from "vue";
import { cachedPlot, plotKey, savePlot, type Plot } from "./toolpathCache";
import type { PreviewInfo } from "./fileLibrary";


export const layerPercent = (layer: number, total: number) =>
  total === 1 ? 50 : (100 * (layer - 1)) / (total - 1);
export function pauseMarks(layers: number[] | undefined, total: number) {
  return (layers ?? [])
    .filter((n) => Number.isInteger(n) && n >= 1 && n <= total)
    .map((layer) => ({ layer, percent: layerPercent(layer, total) }));
}
export function sliceColors(info: PreviewInfo) {
  const used = info.filaments?.filter((f) => f.grams > 0) ?? [];
  const colors = new Map<number, string>();
  for (const item of used) {
    if (item.color && /^#[0-9a-f]{6}/i.test(item.color)) {
      const color = item.color.slice(0, 7);
      if (item.id) colors.set(item.id - 1, color);
      if (used.length === 1) colors.set(-1, color);
    }
  }
  for (const f of info.slice?.filaments ?? []) {
    if (!colors.has(f.id - 1) && f.color && /^[0-9a-f]{6}$/i.test(f.color))
      colors.set(f.id - 1, "#" + f.color);
  }
  return colors;
}
export function createReader() {
  const step = ref(""),
    percent = ref<number>();
  async function read(
    info: PreviewInfo,
    get: () => Promise<Response>,
    signal: AbortSignal,
    persist: boolean,
  ) {
    step.value = "正在检查浏览器缓存…";
    percent.value = undefined;
    const key = plotKey(info);
    const hit = key ? await cachedPlot(key) : undefined;
    signal.throwIfAborted();
    if (hit) return hit;
    step.value = "正在从看板读取打印路径…";
    const response = await get();
    if (!response.ok) throw Error(String(response.status));
    step.value = "正在下载打印路径…";
    const source = await response.text();
    signal.throwIfAborted();
    step.value = "浏览器正在解析打印路径…";
    percent.value = 0;
    const worker = new Worker(
      new URL("./toolpath.worker.ts", import.meta.url),
      { type: "module" },
    );
    let abort: () => void = () => {};
    try {
      const plot = await new Promise<Plot>((resolve, reject) => {
        abort = () => reject(signal.reason);
        signal.addEventListener("abort", abort, { once: true });
        worker.onmessage = ({ data }) => {
          if (typeof data?.percent === "number") percent.value = data.percent;
          else if (!data || data === "too-large") reject(Error(String(data)));
          else resolve(data);
        };
        worker.onerror = () => reject(Error("worker"));
        worker.postMessage(source);
      });
      if (key && persist) void savePlot(key, plot);
      return plot;
    } finally {
      worker.terminate();
      signal.removeEventListener("abort", abort);
    }
  }
  return { step, percent, read };
}
// One active task owns the worker. Closing the dialog must not abort the card's read.
export function taskReader() {
  const reader = createReader();
  let pending: Promise<Plot> | undefined,
    controller = new AbortController(),
    identity = "";
  function reset() {
    controller.abort();
    controller = new AbortController();
    pending = undefined;
  }
  function load(url: string, info: PreviewInfo) {
    const key = url + ":" + plotKey(info);
    if (identity !== key) {
      reset();
      identity = key;
    }
    const { signal } = controller;
    return (pending ??= reader
      .read(info, () => fetch(url + "/paths", { signal }), signal, true)
      .catch((err) => {
        if (!signal.aborted) pending = undefined;
        throw err;
      }));
  }
  return { ...reader, load, reset };
}
export const activeReader: InjectionKey<ReturnType<typeof taskReader>> =
  Symbol("activePlot");
