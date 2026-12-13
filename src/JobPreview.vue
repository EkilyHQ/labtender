<script setup lang="ts">
import {
  ref,
  watch,
  onMounted,
  onBeforeUnmount,
  onDeactivated,
  computed,
} from "vue";
import {
  Pause,
  ZoomIn,
  ZoomOut,
  RotateCcw,
  Expand,
  Minimize,
} from "lucide-vue-next";
import { cachedPlot, plotKey, savePlot, type Plot } from "./toolpathCache";
import type { SliceInfo } from "./fileLibrary";
const props = defineProps<{
  base: string;
  layer: number | null;
  archived?: boolean;
  queued?: boolean;
  hideMeta?: boolean;
}>();
const label = computed(() =>
  props.queued ? "排队切片" : props.archived ? "归档切片" : "当前切片",
);
type Info = {
  slice?: SliceInfo;
  sha256?: string;
  pathVersion?: number;
  filename: string;
  plate: number;
  size: number;
  cover?: boolean;
  top: boolean;
  paths: boolean;
  pauseLayers?: number[];
  grams?: number;
  seconds?: number;
  filaments?: { type: string; grams: number; color?: string | null }[];
};
const emit = defineEmits<{ loaded: [info: Info] }>();
const info = ref<Info>();
const mode = ref("cover"),
  error = ref(""),
  zoom = ref(1),
  current = ref(1),
  total = ref(0),
  single = ref(false),
  large = ref(false);
const pauses = computed(() =>
  (info.value?.pauseLayers ?? []).filter(
    (n) => Number.isInteger(n) && n >= 1 && n <= total.value,
  ),
);
const canvas = ref<HTMLCanvasElement>(),
  box = ref<HTMLDivElement>();
const materials = computed(() =>
  Array.from(new Set(info.value?.filaments?.map((x) => x.type))).join(" / "),
);
let angle = -0.3,
  tilt = 0.96,
  frame = 0,
  worker: Worker | undefined,
  drag: number[] | undefined;
let plot: Plot | undefined;
const controller = new AbortController();
const signal = controller.signal;
let reading = false;
const tooLargeMessage = "路径超过 200 万条线段，请切换到模型图或俯视图";
async function load() {
  error.value = "";
  try {
    const r = await fetch(props.base, { signal });
    if (!r.ok) throw Error();
    const data: Info = await r.json();
    if (signal.aborted) return;
    info.value = data;
    emit("loaded", data);
    if (data.cover === false && data.top) mode.value = "top";
  } catch {
    if (!signal.aborted) error.value = label.value + "暂不可用";
  }
}
function reset() {
  zoom.value = 1;
  angle = -0.3;
  tilt = 0.96;
  schedule();
}
const used = computed(
  () => info.value?.filaments?.filter((f) => f.grams > 0) ?? [],
);
async function select(next: string) {
  mode.value = next;
  error.value = "";
  reset();
  if (next !== "paths" || plot || reading) return;
  reading = true;
  function show(data: Plot) {
    plot = data;
    total.value = data.layers.length - 1;
    current.value = total.value;
    reading = false;
    worker?.terminate();
    schedule();
  }
  function failed() {
    worker?.terminate();
    reading = false;
    if (!signal.aborted && mode.value === "paths")
      error.value = "无法生成逐层路径";
  }
  try {
    const key = info.value && plotKey(info.value);
    if (key) {
      const hit = await cachedPlot(key);
      if (signal.aborted) return;
      if (hit) return show(hit);
    }
    const response = await fetch(props.base + "/paths", { signal });
    if (!response.ok) throw Error();
    const source = await response.text();
    if (signal.aborted) return;
    worker = new Worker(new URL("./toolpath.worker.ts", import.meta.url), {
      type: "module",
    });
    worker.onmessage = ({ data }) => {
      if (data === "too-large") {
        failed();
        if (!signal.aborted && mode.value === "paths")
          error.value = tooLargeMessage;
        return;
      }
      if (!data) {
        failed();
        return;
      }
      if (key) void savePlot(key, data);
      show(data);
    };
    worker.onerror = failed;
    worker.postMessage(source);
  } catch {
    failed();
  }
}
function schedule() {
  cancelAnimationFrame(frame);
  frame = requestAnimationFrame(draw);
}
function draw() {
  const el = canvas.value;
  if (!plot || !el || mode.value !== "paths" || !el.clientWidth) return;
  const ctx = el.getContext("2d");
  if (!ctx) return;
  const { points: p, layers, minX, minY, maxX, maxY } = plot;
  const ratio = Math.min(devicePixelRatio, 2);
  const w = (el.width = Math.round(el.clientWidth * ratio)),
    h = (el.height = Math.round(el.clientHeight * ratio));
  const cx = (minX + maxX) / 2,
    cy = (minY + maxY) / 2;
  const ca = Math.cos(angle),
    sa = Math.sin(angle),
    ct = Math.cos(tilt),
    st = Math.sin(tilt);
  const sx = maxX - minX,
    sy = maxY - minY,
    sz = p[p.length - 1];
  const scale =
    0.88 *
    zoom.value *
    Math.min(
      w / (Math.abs(sx * ca) + Math.abs(sy * sa) || 1),
      h / ((Math.abs(sy * ca) + Math.abs(sx * sa)) * st + sz * ct || 1),
    );
  ctx.translate(w / 2, h / 2);
  ctx.lineWidth = Math.max(0.8, Math.min(4, scale * 0.38));
  const split = layers[current.value - 1],
    end = layers[current.value];
  for (const [start, stop, color] of [
    [0, single.value ? 0 : split, "#4a9488"],
    [split, end, "#bff594"],
  ] as const) {
    ctx.strokeStyle = color;
    ctx.beginPath();
    for (let k = start; k < stop; k += 3) {
      const x = p[k] - cx,
        y = p[k + 1] - cy;
      const u = scale * (x * ca - y * sa),
        v = -scale * ((x * sa + y * ca) * st + (p[k + 2] - sz / 2) * ct);
      // Bound the canvas path size on dense plates.
      if (k > start && (k - start) % (6 * 16384) === 0) {
        ctx.stroke();
        ctx.beginPath();
      }
      if (k % 6 === 0) ctx.moveTo(u, v);
      else ctx.lineTo(u, v);
    }
    ctx.stroke();
  }
}
function move(e: PointerEvent) {
  if (!drag) return;
  angle += (e.clientX - drag[0]) * 0.012;
  tilt = Math.max(
    0.1,
    Math.min(Math.PI / 2, tilt + (e.clientY - drag[1]) * 0.012),
  );
  drag = [e.clientX, e.clientY];
  schedule();
}
function wheel(event: WheelEvent) {
  if (!large.value && !event.ctrlKey) return;
  event.preventDefault();
  resize(event.deltaY > 0 ? 0.92 : 1.08);
}
function resize(factor: number) {
  zoom.value = Math.min(5, Math.max(0.5, zoom.value * factor));
}
function escape(e: KeyboardEvent) {
  if (e.key === "Escape" && large.value) {
    e.preventDefault();
    e.stopImmediatePropagation();
    large.value = false;
  }
}
watch([zoom, current, single, large, mode], schedule, { flush: "post" });
const observer = new ResizeObserver(schedule);
onMounted(() => {
  load();
  observer.observe(box.value!);
  window.addEventListener("keydown", escape, true);
});
onDeactivated(() => {
  large.value = false;
});
onBeforeUnmount(() => {
  controller.abort();
  observer.disconnect();
  worker?.terminate();
  cancelAnimationFrame(frame);
  window.removeEventListener("keydown", escape, true);
});
</script>
<template>
  <div class="job" ref="box" :class="{ large, archived }">
    <slot v-if="archived && !large" name="archive" :filename="info?.filename" />
    <div class="visual">
      <div class="tools">
        <div class="modes" role="group" aria-label="预览视图" :data-mode="mode">
          <button
            v-for="[key, label] in [
              ['cover', '模型图'],
              ['top', '俯视图'],
              ['paths', '逐层路径'],
            ]"
            :key="key"
            :aria-pressed="mode === key"
            :disabled="
              !info ||
              (key === 'cover' && info.cover === false) ||
              (key === 'top' && !info.top) ||
              (key === 'paths' && !info.paths)
            "
            @click="select(key)"
          >
            {{ label }}
          </button>
        </div>
        <button class="icon push" aria-label="缩小预览" @click="resize(0.8)">
          <ZoomOut />
        </button>
        <button class="icon" aria-label="放大预览" @click="resize(1.25)">
          <ZoomIn />
        </button>
        <button class="icon" aria-label="重置视角" @click="reset">
          <RotateCcw />
        </button>
        <button
          class="icon"
          :aria-label="large ? '退出模型全屏' : '全屏预览'"
          @click="large = !large"
        >
          <Minimize v-if="large" /><Expand v-else />
        </button>
      </div>
      <div class="stage" @wheel="wheel">
        <div v-if="error" role="alert">
          {{ error }}
          <button
            v-if="error !== tooLargeMessage"
            @click="info ? select(mode) : load()"
          >
            重试
          </button>
        </div>
        <div v-else-if="!info" role="status">
          {{ archived ? "正在读取归档…" : "正在加载切片…" }}
        </div>
        <template v-else-if="mode === 'paths'">
          <canvas
            ref="canvas"
            aria-label="打印挤出路径"
            @pointerdown="
              canvas?.setPointerCapture($event.pointerId);
              drag = [$event.clientX, $event.clientY];
            "
            @lostpointercapture="drag = undefined"
            @pointermove="move"
          ></canvas>
          <span v-if="!total" role="status">正在整理逐层路径…</span>
          <span v-else class="hint">拖动旋转 · 挤出路径示意</span>
        </template>
        <div v-else-if="mode === 'cover' && info.cover === false" role="status">
          切片未包含模型图
        </div>
        <div class="picture" v-else>
          <img
            :key="mode"
            :src="base + '/' + mode"
            :style="{ width: zoom * 100 + '%', height: zoom * 100 + '%' }"
            :alt="label + '预览'"
            @error="error = '无法读取预览图'"
          />
        </div>
      </div>
      <div class="layers" v-if="mode === 'paths' && total">
        <span class="layer-count"
          ><span :style="{ width: String(total).length + 'ch' }">{{
            current
          }}</span>
          / {{ total }} 层</span
        >
        <div class="layer-slider">
          <div v-if="pauses.length" class="pause-rail">
            <button
              v-for="n in pauses"
              :key="n"
              type="button"
              class="pause-mark"
              :style="{
                left: total === 1 ? '50%' : ((n - 1) / (total - 1)) * 100 + '%',
              }"
              :title="'第 ' + n + ' 层暂停 · 点击预览'"
              :aria-label="'预览第 ' + n + ' 层暂停点'"
              :aria-pressed="current === n"
              @click="current = n"
            >
              <Pause
                :size="11"
                fill="currentColor"
                aria-hidden="true"
              /><span>{{ n }}</span>
            </button>
          </div>
          <input
            type="range"
            min="1"
            :max="total"
            v-model.number="current"
            aria-label="预览层"
          />
        </div>
        <button v-if="layer && layer <= total" @click="current = layer">
          {{ archived ? "最后层" : "当前层" }}
        </button>
        <label><input type="checkbox" v-model="single" />单层</label>
      </div>
    </div>
    <div class="meta" v-if="info && !hideMeta">
      <b v-if="!archived">{{ info.filename }}</b>
      <span v-if="!queued">第 {{ info.plate }} 盘</span
      ><span>{{ (info.size / 1048576).toFixed(2) }} MB</span
      ><span v-if="info.grams">预计 {{ materials }} {{ info.grams }} g</span>
      <span v-if="info.seconds && !queued"
        >预计总时长 {{ Math.ceil(info.seconds / 60) }} 分钟</span
      >
      <span
        class="used"
        v-if="used.length"
        role="list"
        aria-label="切片所用耗材"
      >
        <span
          v-for="(f, i) in used"
          :key="i"
          role="listitem"
          :title="[f.type, f.color, f.grams + ' g'].filter(Boolean).join(' · ')"
          :aria-label="
            [f.type, f.color, f.grams + ' g'].filter(Boolean).join(' · ')
          "
          :style="{ backgroundColor: f.color || undefined }"
          >{{ f.color ? "" : "?" }}</span
        >
      </span>
    </div>
  </div>
</template>
<style scoped>
.job {
  border-radius: 0 0 13px 13px;
  overflow: hidden;
  background: var(--card);
}
.visual {
  min-width: 0;
  container-type: inline-size;
}
.tools,
.layers,
.meta {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 9px 14px;
  flex-wrap: wrap;
  font-size: 13px;
  color: var(--sub);
}
.tools button:not(.icon),
.layers button {
  padding: 7px 9px;
  border-radius: 7px;
}
.modes {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  position: relative;
  isolation: isolate;
  border-radius: 10px;
  background: var(--bg);
  padding: 3px;
}
.modes::before {
  content: "";
  position: absolute;
  inset: 3px auto 3px 3px;
  width: calc((100% - 6px) / 3);
  background: var(--card);
  box-shadow:
    0 1px 3px #07153020,
    0 0 0 1px var(--hairline);
  border-radius: 7px;
  z-index: -1;
}
.modes[data-mode="top"]::before {
  transform: translateX(100%);
}
.modes[data-mode="paths"]::before {
  transform: translateX(200%);
}
.modes button {
  text-align: center;
  white-space: nowrap;
}
.modes [aria-pressed="true"] {
  color: var(--accent);
  font-weight: 620;
}
@media (prefers-reduced-motion: no-preference) {
  .modes::before {
    transition: transform 0.26s cubic-bezier(0.2, 0.8, 0.2, 1);
  }
}
@media (prefers-contrast: more) {
  .modes [aria-pressed="true"] {
    outline: 1px solid currentColor;
  }
}
.layers button {
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}
.stage {
  aspect-ratio: 16/10;
  display: grid;
  place-items: center;
  position: relative;
  background: radial-gradient(ellipse at center, #2f415e, #101a2b);
  color: #edf3ff;
}
.stage button {
  color: #bff594;
  padding: 8px;
}
.picture,
canvas {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
}
.picture {
  overflow: auto;
  display: flex;
}
.picture img {
  margin: auto;
  flex: none;
  object-fit: contain;
}
canvas {
  cursor: grab;
  touch-action: none;
}
canvas:active {
  cursor: grabbing;
}
.hint {
  position: absolute;
  bottom: 6px;
  left: 12px;
  color: #c7d6ec;
  font-size: 12px;
  pointer-events: none;
}
.meta {
  gap: 4px 15px;
  padding: 13px 16px;
}
.meta b {
  width: 100%;
  color: var(--ink);
  overflow-wrap: anywhere;
}
.layers {
  border-bottom: 1px solid var(--line);
}
.layer-count {
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.layer-count span {
  display: inline-block;
  text-align: right;
}
.layer-slider {
  min-width: 78px;
  flex: 1;
  position: relative;
}
.layers:has(.pause-rail) {
  padding-top: 32px;
}
.pause-rail {
  position: absolute;
  left: 8px;
  right: 8px;
  bottom: 100%;
  height: 24px;
}
.layers .pause-mark {
  position: absolute;
  top: 0;
  /* Keep centering independent of the shared button press transform. */
  translate: -50% 0;
  height: 21px;
  width: max-content;
  white-space: nowrap;
  display: flex;
  align-items: center;
  gap: 2px;
  padding: 0 5px;
  background: var(--amber);
  color: var(--alert);
  font-size: 11px;
  border-radius: 6px;
  cursor: pointer;
}
.pause-mark::after {
  content: "";
  position: absolute;
  top: 100%;
  left: 50%;
  transform: translateX(-50%);
  border: 4px solid transparent;

  border-top-color: var(--amber);
}
.layers .pause-mark:is(:hover, :focus-visible, [aria-pressed="true"]) {
  background: #ffbf52;
  color: #472800;
  z-index: 1;
}
.layers .pause-mark:is(:hover, :focus-visible, [aria-pressed="true"])::after {
  border-top-color: #ffbf52;
}
.layers .pause-mark:is(:hover, :focus-visible) {
  z-index: 2;
}
@container (max-width:435px) {
  .layers:has(.pause-rail) {
    padding-top: 30px;
  }
  .layers .pause-mark {
    padding: 0 3px;
  }
}
.layers input[type="range"] {
  width: 100%;
  display: block;
  margin: 0;
  accent-color: var(--accent);
}
.large {
  position: fixed;
  inset: 0;
  z-index: 10;
  display: flex;
  flex-direction: column;
  overflow: auto;
}
.large .stage {
  flex: 1;
  aspect-ratio: auto;
  min-height: 200px;
}
@container (max-width:435px) {
  .tools,
  .layers {
    gap: 2px;
    padding: 6px;
  }
  .tools button:not(.icon) {
    padding: 7px 5px;
    font-size: 12px;
  }
  .icon {
    width: 28px;
  }
  .layers {
    font-size: 12px;
  }
}

@container (max-width:345px) {
  .modes {
    width: 100%;
  }
  .tools .icon {
    height: 40px;
    width: 42px;
  }
  .tools {
    justify-content: space-evenly;
  }
  .tools .push {
    margin-left: 0;
  }
}
.job:not(.large) {
  border-radius: 0;
  overflow: visible;
  background: transparent;
}
.job:not(.large) .tools {
  padding-inline: 0;
}
.job:not(.large) .stage {
  width: 100%;
  border-radius: 12px;
  overflow: hidden;
  max-height: min(42dvh, 340px);
}
.job:not(.large) .meta {
  padding: 0.75rem 0 0;
  gap: 0.32rem 0.8rem;
  font-size: 0.8rem;
}
.large .visual {
  flex: 1;
  display: flex;
  flex-direction: column;
}
.large .meta {
  display: none;
}
.used {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-left: auto;
  justify-content: flex-end;
}
.used span {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  box-shadow:
    inset 0 0 0 1px #16243b33,
    0 0 0 1px var(--line);
  text-align: center;
  font: 10px/14px system-ui;
  cursor: help;
}
</style>
