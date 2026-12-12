<script setup lang="ts">
import { ref, watch, onMounted, onBeforeUnmount, computed } from "vue";
import { ZoomIn, ZoomOut, RotateCcw, Expand, Minimize } from "lucide-vue-next";
const props = defineProps<{
  base: string;
  layer: number | null;
  archived?: boolean;
}>();
type Info = {
  filename: string;
  plate: number;
  size: number;
  cover?: boolean;
  top: boolean;
  paths: boolean;
  grams?: number;
  seconds?: number;
  filaments?: { type: string; grams: number; color?: string | null }[];
};
const info = ref<Info>();
const mode = ref("cover"),
  error = ref(""),
  zoom = ref(1),
  current = ref(1),
  total = ref(0),
  single = ref(false),
  large = ref(false);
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
let plot:
  | {
      points: Float32Array;
      layers: number[];
      minX: number;
      minY: number;
      maxX: number;
      maxY: number;
    }
  | undefined;
const controller = new AbortController();
const signal = controller.signal;
let reading = false;
async function load() {
  error.value = "";
  try {
    const r = await fetch(props.base, { signal });
    if (!r.ok) throw Error();
    const data: Info = await r.json();
    info.value = data;
    if (data.cover === false && data.top) mode.value = "top";
  } catch {
    if (!signal.aborted)
      error.value = props.archived ? "归档切片暂不可用" : "当前切片暂不可用";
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
  function failed() {
    worker?.terminate();
    reading = false;
    if (!signal.aborted && mode.value === "paths")
      error.value = "无法生成逐层路径";
  }
  try {
    const response = await fetch(props.base + "/paths", { signal });
    if (!response.ok) throw Error();
    const source = await response.text();
    if (signal.aborted) return;
    worker = new Worker(new URL("./toolpath.worker.ts", import.meta.url), {
      type: "module",
    });
    worker.onmessage = ({ data }) => {
      if (!data) {
        failed();
        return;
      }
      plot = data;
      total.value = data.layers.length - 1;
      current.value = total.value;
      reading = false;
      worker?.terminate();
      schedule();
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
          <button @click="info ? select(mode) : load()">重试</button>
        </div>
        <div v-else-if="!info" role="status">
          {{ archived ? "正在读取归档…" : "正在从打印机读取切片…" }}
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
            :alt="archived ? '归档切片预览' : '当前切片预览'"
            @error="error = '无法读取预览图'"
          />
        </div>
      </div>
      <div class="layers" v-if="mode === 'paths' && total">
        <span>{{ current }} / {{ total }} 层</span>
        <input
          type="range"
          min="1"
          :max="total"
          v-model.number="current"
          aria-label="预览层"
        />
        <button v-if="layer && layer <= total" @click="current = layer">
          {{ archived ? "最后层" : "当前层" }}
        </button>
        <label><input type="checkbox" v-model="single" />单层</label>
      </div>
    </div>
    <div class="meta" v-if="info">
      <template v-if="!archived">
        <h3>文件详情</h3>
        <b>{{ info.filename }}</b>
      </template>
      <span>第 {{ info.plate }} 盘</span
      ><span>{{ (info.size / 1048576).toFixed(2) }} MB</span
      ><span v-if="info.grams">预计 {{ materials }} {{ info.grams }} g</span>
      <span v-if="info.seconds"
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
.layers input[type="range"] {
  min-width: 78px;
  flex: 1;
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
.meta h3 {
  width: 100%;
  margin: 0 0 6px;
  color: var(--ink);
}
@container (min-width:720px) {
  .job:not(.large, .archived) {
    display: grid;
    grid-template-columns: minmax(0, 1fr) clamp(235px, 32%, 400px);
  }
  .job:not(.large, .archived) .meta {
    display: grid;
    align-content: start;
    padding: 24px;
    gap: 14px;
    border-left: 1px solid var(--line);
  }
  .job:not(.large, .archived) .meta b {
    border-bottom: 1px solid var(--line);
    padding-bottom: 14px;
  }
}
.job.archived:not(.large) {
  border-radius: 0;
  overflow: visible;
  background: transparent;
}
.archived:not(.large) .tools {
  padding-inline: 0;
}
.archived:not(.large) .stage {
  width: 100%;
  border-radius: 10px;
  overflow: hidden;
  max-height: 16rem;
}
.archived:not(.large) .meta {
  padding: 0.6rem 0 0;
  gap: 0.25rem 0.8rem;
  font-size: 0.775rem;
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
