<script setup lang="ts">
import { Checkbox } from "@/components/ui/checkbox";
import { Button } from "@/components/ui/button";
import SliceRail from "./SliceRail.vue";

import {
  ref,
  shallowRef,
  inject,
  watch,
  onMounted,
  onBeforeUnmount,
  onDeactivated,
  computed,
} from "vue";
import {
  ArrowDownToLine,
  Pause,
  Play,
  StepBack,
  StepForward,
  ZoomIn,
  ZoomOut,
  RotateCcw,
  Expand,
  Minimize,
} from "@lucide/vue";
import type { Plot } from "./toolpathCache";
import {
  activeReader,
  createReader,
  sliceColors,
  pauseMarks,
} from "./slicePlot";
import {
  initialView,
  extrusionRenderer,
  plateView,
  renderPaths,
  colorRuns,
  layerTrack,
  frameBed,
  surface,
  plateName,
} from "./plateView";
import type { PreviewInfo as Info, ReslicePreview } from "./fileLibrary";
import { uploadPaths, type UploadPreview } from "./jobUpload";
import FileDownload from "./FileDownload.vue";
const props = defineProps<{
  base: string | UploadPreview | ReslicePreview;
  download?: string;
  layer: number | null;
  archived?: boolean;
  queued?: boolean;
  hideMeta?: boolean;
}>();
const label = computed(() =>
  typeof props.base !== "string"
    ? "motion" in props.base
      ? "重切结果"
      : "上传切片"
    : props.base.startsWith("/manage/files/library/")
      ? "文件预览"
      : props.queued
        ? "排队切片"
        : props.archived
          ? "归档切片"
          : "当前切片",
);
const emit = defineEmits<{ loaded: [info: Info] }>();
const info = ref<Info>();
const error = ref(""),
  view = ref(initialView()),
  current = ref(1),
  total = ref(0),
  single = ref(false),
  large = ref(false);
const pauses = computed(() => pauseMarks(info.value?.pauseLayers, total.value));
const canvas = ref<HTMLCanvasElement>(),
  bed = ref<HTMLCanvasElement>(),
  box = ref<HTMLDivElement>();
const previewFailure = ref(""),
  imageFailed = ref(false);
const picture = computed(() =>
  typeof props.base !== "string"
    ? props.base.image
    : info.value?.cover !== false
      ? props.base + "/cover"
      : info.value?.top
        ? props.base + "/top"
        : null,
);
const plate = computed(
  () => info.value?.slice?.bed || plateName(info.value?.bedType),
);
const board = computed(() => {
  const item = info.value;
  if (
    !item?.bedBounds ||
    !/^Bambu Lab (A1|X2D)$/i.test(item.printerModel || "")
  )
    return;
  const [x, y, x1, y1] = item.bedBounds;
  if (x === 0 && y === 0 && x1 === 256 && y1 === 256)
    return surface(item.bedType);
});
const top = computed(
  () => view.value.angle === 0 && view.value.tilt === Math.PI / 2,
);

const materials = computed(() =>
  Array.from(new Set(info.value?.filaments?.map((x) => x.type))).join(" / "),
);
let frame = 0;
let plot: Plot | undefined;
const segment = ref(0);
const segmentCount = computed(() => {
  if (!total.value || !plot) return 0;
  return (plot.layers[current.value] - plot.layers[current.value - 1]) / 6;
});
const playing = ref(false);
let timer: number | undefined;
function stopPlayback() {
  window.clearInterval(timer);
  playing.value = false;
}
function seek(n: number) {
  stopPlayback();
  segment.value = Math.max(0, Math.min(n, segmentCount.value));
}
watch([current, total, single], () => seek(segmentCount.value));
function togglePlayback() {
  if (playing.value) return stopPlayback();
  const count = segmentCount.value;
  if (!count) return;
  if (segment.value === count) segment.value = 0;
  playing.value = true;
  // Preview cadence is independent of printer speed. Limit redraws on large plates.
  timer = window.setInterval(() => {
    if (!canvas.value?.clientWidth || document.hidden) return stopPlayback();
    segment.value = Math.min(count, segment.value + Math.ceil(count / 240));
    if (segment.value === count) stopPlayback();
  }, 40);
}
let renderer: ReturnType<typeof extrusionRenderer>;
let passes: ReturnType<typeof colorRuns> = [];
const track = shallowRef<ReturnType<typeof layerTrack>>();
// A native range can blur during pointerdown in WebKit. End the drag
// on pointer release, cancellation or window blur, not the input's blur.
const dragging = ref(false);
function hideTip() {
  dragging.value = false;
}
const position = computed(() =>
  total.value > 1 ? (current.value - 1) / (total.value - 1) : 0.5,
);
const tints = computed(() =>
  (track.value?.layerTools[current.value - 1] ?? []).map((id) => {
    const item =
      used.value.find((f) => f.id === id + 1) ??
      (used.value.length === 1 ? used.value[0] : undefined);
    const spec = info.value?.slice?.filaments?.find(
      (f) => f.id === (item?.id ?? id + 1),
    );
    const hex =
      item?.color?.slice(0, 7).toUpperCase() ??
      (spec?.color ? "#" + spec.color : null);
    const name =
      spec?.color?.toUpperCase() === hex?.slice(1)
        ? spec?.colorName
        : undefined;
    const material = spec?.materialName || spec?.type || item?.type;
    return {
      id,
      hex,
      name: [name || hex || "颜色未知", material].filter(Boolean).join(" · "),
    };
  }),
);

const controller = new AbortController();
const signal = controller.signal;
let reading = false;
const shared = inject(activeReader, undefined);
const reader = createReader();
const live =
  shared &&
  !props.archived &&
  !props.queued &&
  typeof props.base === "string" &&
  props.base.includes("/job/")
    ? shared
    : undefined;
const { step, percent } = live ?? reader;
const rendered = ref(false);
const loadingLabel = computed(() =>
  info.value ? step.value : props.archived ? "正在读取归档…" : "正在加载切片…",
);
const tooLargeMessage = "路径超过 200 万条线段，无法显示 3D";
async function load() {
  error.value = "";
  try {
    let data: Info;
    if (typeof props.base === "string") {
      const r = await fetch(props.base, { signal });
      if (!r.ok) throw Error();
      data = await r.json();
    } else {
      data = props.base.info;
    }
    if (signal.aborted) return;
    info.value = data;
    emit("loaded", data);
    if (data.paths) void readPlot();
    else
      previewFailure.value = data.cachedOnly
        ? "暂时只能查看缩略图"
        : "切片未提供可用路径";
  } catch {
    if (!signal.aborted) error.value = label.value + "暂不可用";
  }
}
function reset(overhead = false) {
  view.value = initialView();
  if (overhead) {
    view.value.angle = 0;
    view.value.tilt = Math.PI / 2;
  }
}
const used = computed(
  () => info.value?.filaments?.filter((f) => f.grams > 0) ?? [],
);
async function readPlot() {
  if (plot || reading) return;
  previewFailure.value = "";
  reading = true;
  percent.value = undefined;
  const base = props.base,
    meta = info.value!;
  try {
    const data =
      live && typeof base === "string"
        ? await live.load(base, meta)
        : await reader.read(
            meta,
            async () =>
              typeof base === "string"
                ? fetch(base + "/paths", { signal })
                : "motion" in base
                  ? new Response(base.motion)
                  : uploadPaths(base, signal),
            signal,
            typeof base === "string",
          );
    if (signal.aborted) return;
    step.value = "正在绘制 3D 预览…";
    percent.value = undefined;
    plot = data;
    renderer = extrusionRenderer(data);
    const colors = sliceColors(meta);
    passes = colorRuns(data, colors);
    track.value = layerTrack(data, colors);
    total.value = data.layers.length - 1;
    current.value = total.value;
    schedule();
  } catch (e) {
    if (!signal.aborted)
      previewFailure.value =
        e instanceof Error && e.message === "too-large"
          ? tooLargeMessage
          : e instanceof Error &&
              e.message === "409" &&
              typeof base !== "string"
            ? "暂存切片不可用，请重新选择文件"
            : "无法生成三维预览";
  } finally {
    reading = false;
  }
}
function schedule() {
  cancelAnimationFrame(frame);
  frame = requestAnimationFrame(draw);
}
let lastSize = "";
const sizeKey = (el: HTMLElement) =>
  [el.clientWidth, el.clientHeight, window.devicePixelRatio].join("/");
function draw() {
  const el = canvas.value;
  if (!plot || !el || !bed.value || !el.clientWidth) return;
  const bounds = info.value?.bedBounds;
  const f = plateView(
    bed.value,
    plot,
    frameBed(plot, bounds),
    !!bounds,
    view.value,
    board.value,
  );
  renderPaths(
    el,
    plot,
    f,
    current.value,
    single.value,
    passes,
    renderer,
    single.value ? segment.value : undefined,
  );
  lastSize = sizeKey(el);
  el.dataset.ready = "true";
  rendered.value = true;
}
const pointers = new Map<number, PointerEvent>();
function grab(e: PointerEvent) {
  if (!total.value) return;
  canvas.value?.setPointerCapture(e.pointerId);
  pointers.set(e.pointerId, e);
}
function move(e: PointerEvent) {
  const prev = pointers.get(e.pointerId);
  if (!prev) return;
  const other = Array.from(pointers.values()).find(
    (p) => p.pointerId !== e.pointerId,
  );
  const dx = e.clientX - prev.clientX,
    dy = e.clientY - prev.clientY;
  pointers.set(e.pointerId, e);
  if (other) {
    const distance = (p: PointerEvent) =>
      Math.hypot(p.clientX - other.clientX, p.clientY - other.clientY);
    if (distance(prev) > 0) resize(distance(e) / distance(prev));
  }
  if (other || e.shiftKey || e.buttons === 2) {
    view.value.x += dx / (other ? 2 : 1);
    view.value.y += dy / (other ? 2 : 1);
  } else orbit(dx, dy);
}
function orbit(dx: number, dy: number) {
  view.value.angle += dx * 0.012;
  view.value.tilt = Math.max(
    0.1,
    Math.min(Math.PI / 2, view.value.tilt + dy * 0.012),
  );
}
function wheel(event: WheelEvent) {
  if (!total.value || (!large.value && !event.ctrlKey && !event.shiftKey))
    return;
  event.preventDefault();
  resize(event.deltaY > 0 ? 0.92 : 1.08);
}
function resize(factor: number) {
  view.value.zoom = Math.min(10, Math.max(0.5, view.value.zoom * factor));
}
function escape(e: KeyboardEvent) {
  if (e.key === "Escape" && large.value) {
    e.preventDefault();
    e.stopImmediatePropagation();
    large.value = false;
  }
}
watch([view, current, single, large, segment], schedule, {
  deep: true,
  flush: "post",
});
// Switching between the original and the reslice keeps both canvases.
// A hidden canvas keeps its bitmap, camera and layer until it actually resizes.
const observer = new ResizeObserver(() => {
  const el = canvas.value;
  if (el?.clientWidth && lastSize !== sizeKey(el)) schedule();
});
onMounted(() => {
  window.addEventListener("pointerup", hideTip, true);
  window.addEventListener("pointercancel", hideTip, true);
  window.addEventListener("blur", hideTip);
  load();
  observer.observe(box.value!);
  window.addEventListener("keydown", escape, true);
});
onDeactivated(() => {
  stopPlayback();
  hideTip();
  pointers.clear();
  large.value = false;
});
onBeforeUnmount(() => {
  stopPlayback();
  window.removeEventListener("pointerup", hideTip, true);
  window.removeEventListener("pointercancel", hideTip, true);
  window.removeEventListener("blur", hideTip);
  renderer?.dispose();
  controller.abort();
  observer.disconnect();

  cancelAnimationFrame(frame);
  window.removeEventListener("keydown", escape, true);
});
</script>
<template>
  <div
    class="job overflow-hidden bg-card"
    ref="box"
    :class="{ large, archived }"
  >
    <div class="visual min-w-0 @container">
      <div class="tools">
        <FileDownload
          v-if="download && info && !large"
          :href="download"
          :name="info.filename"
        />
        <Button
          variant="ghost"
          size="icon"
          type="button"
          class="icon push"
          aria-label="俯视图"
          title="俯视图"
          :aria-pressed="top"
          :disabled="!total"
          @click="reset(true)"
        >
          <ArrowDownToLine />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          class="icon"
          aria-label="缩小预览"
          @click="resize(0.8)"
        >
          <ZoomOut />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          class="icon"
          aria-label="放大预览"
          @click="resize(1.25)"
        >
          <ZoomIn />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          class="icon"
          aria-label="重置视角"
          @click="reset()"
        >
          <RotateCcw />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          class="icon"
          :aria-label="large ? '退出模型全屏' : '全屏预览'"
          @click="large = !large"
        >
          <Minimize v-if="large" /><Expand v-else />
        </Button>
      </div>
      <div class="stage grid place-items-center relative" @wheel="wheel">
        <div v-if="error" role="alert">
          {{ error }}
          <Button variant="link" size="inline" @click="load">重试</Button>
        </div>
        <template v-else-if="info">
          <canvas
            ref="bed"
            class="plate pointer-events-none"
            aria-hidden="true"
          ></canvas>
          <canvas
            ref="canvas"
            class="geometry"
            role="img"
            :aria-label="label + '预览'"
            :tabindex="total ? 0 : -1"
            :data-view="top ? 'top' : 'orbit'"
            @pointerdown="grab"
            @contextmenu.prevent
            @lostpointercapture="pointers.delete($event.pointerId)"
            @pointermove="move"
            @keydown.left.prevent="orbit(-10, 0)"
            @keydown.right.prevent="orbit(10, 0)"
            @keydown.up.prevent="orbit(0, 10)"
            @keydown.down.prevent="orbit(0, -10)"
          ></canvas>
          <div
            class="picture overflow-auto flex"
            v-if="!total && picture && !imageFailed"
          >
            <img
              :src="picture"
              :style="{
                width: view.zoom * 100 + '%',
                height: view.zoom * 100 + '%',
              }"
              :alt="label + '预览'"
              @error="imageFailed = true"
            />
          </div>
          <div v-if="previewFailure" class="loading bottom-2" role="status">
            {{ previewFailure }}
            <Button
              variant="link"
              size="inline"
              v-if="
                previewFailure &&
                info.paths &&
                previewFailure !== tooLargeMessage
              "
              @click="readPlot"
            >
              重试
            </Button>
          </div>
          <template v-else-if="rendered">
            <span class="plate-name pointer-events-none left-2.5"
              >{{ plate }}{{ info.bedBounds ? "" : " · 尺寸示意" }}</span
            >
            <span
              v-if="!dragging"
              class="hint pointer-events-none absolute bottom-1.5 left-3 text-2xs"
              >拖动旋转 · 挤出路径示意</span
            >
          </template>
        </template>
        <div
          v-if="!error && !previewFailure && !rendered"
          class="loading load-progress bottom-2"
          role="status"
        >
          <span>{{ loadingLabel }}</span>
          <b v-if="percent != null" aria-hidden="true">{{ percent }}%</b>
          <progress
            :aria-label="loadingLabel"
            max="100"
            :value="percent"
          ></progress>
        </div>
      </div>
      <div class="layers border-b border-b-border" v-if="total">
        <span class="layer-count whitespace-nowrap tabular-nums"
          ><span :style="{ width: String(total).length + 'ch' }">{{
            current
          }}</span>
          / {{ total }} 层</span
        >
        <SliceRail
          :image="track?.image"
          :marks="pauses"
          :selected="current"
          @select="current = $event"
        >
          <div
            v-if="dragging"
            class="tip-rail pointer-events-none"
            aria-hidden="true"
          >
            <span
              class="layer-tip absolute bottom-0 flex flex-wrap wrap-anywhere rounded-md"
              :style="{
                left: position * 100 + '%',
                transform: 'translateX(-' + position * 100 + '%)',
                '--anchor': position * 100 + '%',
              }"
            >
              <span v-for="t in tints" :key="t.id"
                ><i :style="{ backgroundColor: t.hex ?? 'transparent' }"></i
                >{{ t.name }}</span
              >
            </span>
          </div>
          <input
            type="range"
            min="1"
            :max="total"
            v-model.number="current"
            aria-label="预览层"
            :aria-valuetext="
              '第 ' + current + ' 层，' + tints.map((t) => t.name).join('、')
            "
            @pointerdown="dragging = true"
          />
        </SliceRail>
        <Button
          variant="soft"
          size="sm"
          v-if="layer && layer <= total"
          @click="current = layer"
        >
          {{ archived ? "最后层" : "当前层" }}
        </Button>
        <label><Checkbox v-model="single" />单层</label>
      </div>
      <div v-if="single && total" class="walk">
        <template v-if="segmentCount">
          <button
            type="button"
            :aria-label="playing ? '暂停走线' : '播放走线'"
            @click="togglePlayback"
          >
            <component :is="playing ? Pause : Play" fill="currentColor" />
          </button>
          <span>层内走线</span>
          <button
            type="button"
            aria-label="上一段"
            :disabled="!segment"
            @click="seek(segment - 1)"
          >
            <StepBack />
          </button>
          <input
            type="range"
            aria-label="层内走线"
            :aria-valuetext="segment + ' / ' + segmentCount + ' 段'"
            min="0"
            :max="segmentCount"
            :value="segment"
            @pointerdown="stopPlayback"
            @input="seek(($event.target as HTMLInputElement).valueAsNumber)"
          />
          <button
            type="button"
            aria-label="下一段"
            :disabled="segment === segmentCount"
            @click="seek(segment + 1)"
          >
            <StepForward />
          </button>
          <span class="step-count tabular-nums"
            ><span :style="{ width: String(segmentCount).length + 'ch' }">{{
              segment
            }}</span>
            / {{ segmentCount }} 段</span
          >
        </template>
        <span v-else>本层没有挤出走线</span>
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
        class="used flex flex-wrap ml-auto justify-end"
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
  color: var(--muted-foreground);
}
.stage {
  aspect-ratio: 16/10;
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
.tools .icon[aria-pressed="true"] {
  color: var(--accent-foreground);
  background: var(--accent);
}
.loading,
.plate-name,
.hint {
  position: absolute;
  background: #101c30bb;
  border-radius: 6px;
  padding: 4px 8px;
  font-size: 12px;
  max-width: calc(100% - 20px);
  overflow-wrap: anywhere;
}
.load-progress {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 7px;
  width: 240px;
  padding: 10px 12px;
  background: #101c30ed;
  border-radius: 10px;
  font-variant-numeric: tabular-nums;
}
.load-progress progress {
  grid-column: 1/-1;
  width: 100%;
  height: 7px;
  accent-color: #8dbaff;
  color-scheme: dark;
}
.plate-name {
  top: 9px;
}
@container (max-width:430px) {
  .stage .hint {
    display: none;
  }
  .plate-name {
    font-size: 10px;
    top: 5px;
    left: 5px;
  }
}
.hint {
  color: #c7d6ec;
}
.meta {
  gap: 4px 15px;
  padding: 13px 16px;
}
.meta b {
  width: 100%;
  color: var(--foreground);
  overflow-wrap: anywhere;
}
.layers:has(.pause-rail) {
  padding-bottom: 32px;
}
@container (max-width:435px) {
  .layers:has(.pause-rail) {
    padding-bottom: 30px;
  }
}
.walk {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 14px;
  color: var(--muted-foreground);
  font-size: 13px;
  border-bottom: 1px solid var(--border);
}
.walk button {
  display: grid;
  place-items: center;
  padding: 0;
  width: 28px;
  height: 28px;
  border-radius: 50%;
  color: var(--accent-foreground);
}
.walk button:first-child {
  background: var(--accent-foreground);
  color: white;
}
.walk button:disabled {
  opacity: 0.35;
}
.walk svg {
  width: 15px;
  height: 15px;
}
.walk input {
  min-width: 0;
  flex: 1;
  margin: 0;
  height: 26px;
  accent-color: var(--accent-foreground);
  cursor: pointer;
}
.step-count span {
  display: inline-block;
  text-align: right;
}
@container (max-width:420px) {
  .walk {
    padding: 6px;
    gap: 2px;
    font-size: 12px;
    display: grid;
    grid-template-columns: auto auto 1fr auto;
  }
  .walk button:first-child {
    grid-row: 2;
    grid-column: 1;
  }
  .walk > span:first-of-type {
    grid-row: 1;
    grid-column: 1/4;
  }
  .step-count {
    grid-row: 1;
    grid-column: 1/5;
    text-align: right;
    justify-self: end;
  }
  .walk button,
  .walk input {
    grid-row: 2;
  }
  .walk input {
    width: 100%;
  }
}
.layer-count span {
  display: inline-block;
  text-align: right;
}
.tip-rail {
  position: absolute;
  inset: auto -4px calc(100% + 4px);
  z-index: 3;
}
.layer-tip {
  gap: 5px 9px;
  width: max-content;
  max-width: max(100%, min(185px, 60cqw));
  background: #14213a;
  color: white;
  padding: 6px 9px;
  box-shadow: 0 2px 10px #00153540;
  font-size: 12px;
  line-height: 16px;
}
.layer-tip::after {
  content: "";
  position: absolute;
  top: 100%;
  left: clamp(10px, var(--anchor), 100% - 10px);
  transform: translateX(-50%);
  border: 5px solid transparent;
  border-top-color: #14213a;
}
.layer-tip span {
  display: flex;
  align-items: center;
  gap: 5px;
}
.layer-tip i {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  box-shadow: inset 0 0 0 1px #ffffff70;
  flex: none;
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
  .icon {
    width: 28px;
  }
  .layers {
    font-size: 12px;
  }
}

@container (max-width:360px) {
  .tools :deep(.download-label) {
    display: none;
  }
}
@container (max-width:345px) {
  .tools .icon {
    height: 40px;
    width: min(42px, 14cqw);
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
@media (min-width: 960px) {
  .job.archived:not(.large) {
    padding-block: 8px 20px;
  }
  .job.archived:not(.large) .stage {
    max-height: max(260px, 100dvh - 340px);
  }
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
  gap: 5px;
}
.used span {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  box-shadow:
    inset 0 0 0 1px #16243b33,
    0 0 0 1px var(--border);
  text-align: center;
  font: 10px/14px system-ui;
  cursor: help;
}
</style>
