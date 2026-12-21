<script setup lang="ts">
import { computed, ref, onMounted, onBeforeUnmount, watch } from "vue";
import {
  ChevronLeft,
  ChevronRight,
  Download,
  ZoomIn,
  ZoomOut,
  RotateCw,
  Scan,
  X,
  LoaderCircle,
} from "@lucide/vue";
const props = defineProps<{
  images: { src: string; caption: string }[];
  start: string;
}>();
const emit = defineEmits<{ close: [] }>();
const modal = ref<HTMLDialogElement>(),
  stage = ref<HTMLElement>(),
  img = ref<HTMLImageElement>();
const index = ref(props.images.findIndex((i) => i.src === props.start));
const current = computed(() => props.images[index.value]);
const z = ref(1),
  x = ref(0),
  y = ref(0),
  rotation = ref(0),
  error = ref(false),
  ready = ref(false),
  retry = ref(0);
const width = ref(0),
  height = ref(0);
type Point = { x: number; y: number };
const points = new Map<number, Point>();
let origin: Point | undefined;
function clamp() {
  const rect = stage.value!.getBoundingClientRect();
  const dx = Math.max(
    0,
    ((rotation.value % 180 ? height : width).value * z.value - rect.width) / 2,
  );
  const dy = Math.max(
    0,
    ((rotation.value % 180 ? width : height).value * z.value - rect.height) / 2,
  );
  x.value = Math.max(-dx, Math.min(dx, x.value));
  y.value = Math.max(-dy, Math.min(dy, y.value));
}
function fit() {
  const el = img.value,
    box = stage.value;
  if (!el?.naturalWidth || !box) return;
  const w = box.clientWidth,
    h = box.clientHeight;
  const scale = Math.min(
    1,
    (rotation.value % 180 ? h : w) / el.naturalWidth,
    (rotation.value % 180 ? w : h) / el.naturalHeight,
  );
  width.value = el.naturalWidth * scale;
  height.value = el.naturalHeight * scale;
  z.value = 1;
  x.value = y.value = 0;
}
function zoom(next: number, p?: Point, prev = p) {
  if (!ready.value) return;
  const rect = stage.value!.getBoundingClientRect(),
    cx = rect.left + rect.width / 2,
    cy = rect.top + rect.height / 2;
  const scale = Math.min(8, Math.max(1, next)),
    ratio = scale / z.value;
  x.value = (p?.x ?? cx) - cx - ((prev?.x ?? cx) - cx - x.value) * ratio;
  y.value = (p?.y ?? cy) - cy - ((prev?.y ?? cy) - cy - y.value) * ratio;
  z.value = scale;
  clamp();
}
function move(step: number) {
  if (!props.images[index.value + step]) return;
  index.value += step;
}
watch(current, () => {
  rotation.value = 0;
  points.clear();
  origin = undefined;
  ready.value = error.value = false;
});
let backdrop = false;
function down(e: PointerEvent) {
  if (e.button !== 0 || points.size >= 2) return;
  backdrop = e.target === stage.value;
  (e.target as HTMLElement).setPointerCapture(e.pointerId);
  points.set(e.pointerId, { x: e.clientX, y: e.clientY });
  origin = points.size === 1 ? points.get(e.pointerId) : undefined;
}
function drag(e: PointerEvent) {
  const last = points.get(e.pointerId);
  if (!last) return;
  const now = { x: e.clientX, y: e.clientY };
  points.set(e.pointerId, now);
  if (points.size === 1) {
    zoom(z.value, now, last);
    return;
  }
  const fixed = [...points.values()].find((v) => v !== now)!;
  const dist = (v: Point) => Math.hypot(v.x - fixed.x, v.y - fixed.y);
  const mid = (v: Point) => ({
    x: (v.x + fixed.x) / 2,
    y: (v.y + fixed.y) / 2,
  });
  zoom((z.value * dist(now)) / Math.max(1, dist(last)), mid(now), mid(last));
}
function up(e: PointerEvent) {
  if (!points.delete(e.pointerId)) return;
  if (e.type === "pointerup" && origin && z.value === 1) {
    const dx = e.clientX - origin.x,
      dy = e.clientY - origin.y;
    if (Math.abs(dx) > Math.max(55, Math.abs(dy) * 1.6)) move(dx < 0 ? 1 : -1);
    else if (backdrop && Math.hypot(dx, dy) < 4 && ready.value) emit("close");
  }
  origin = undefined;
}
function key(e: KeyboardEvent) {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  switch (e.key) {
    case "ArrowLeft":
      move(-1);
      break;
    case "ArrowRight":
      move(1);
      break;
    case "+":
    case "=":
      zoom(z.value * 1.4);
      break;
    case "-":
      zoom(z.value / 1.4);
      break;
    case "0":
      fit();
      break;
    default:
      return;
  }
  e.preventDefault();
}
const observer = new ResizeObserver(() => fit());
onMounted(() => {
  modal.value!.showModal();
  observer.observe(stage.value!);
});
onBeforeUnmount(() => {
  observer.disconnect();
  modal.value?.close();
});
</script>
<template>
  <dialog
    ref="modal"
    aria-label="查看分享图片"
    @cancel.prevent="emit('close')"
    @keydown="key"
  >
    <div class="head">
      <span>{{ current.caption }}</span><small
        >{{ index + 1 }} / {{ images.length }}</small
      >
      <a
        :href="current.src"
        download="工作室图片.jpg"
        title="下载图片"
        aria-label="下载图片"
        ><Download
      /></a>
      <button
        aria-label="关闭图片"
        title="关闭 (Esc)"
        @click="emit('close')"
        autofocus
      >
        <X />
      </button>
    </div>
    <div class="surface-area">
      <div
        ref="stage"
        class="stage"
        :class="{ magnified: z > 1 }"
        @wheel.prevent="
          zoom(z * Math.exp(-Math.sign($event.deltaY) * 0.18), {
            x: $event.clientX,
            y: $event.clientY,
          })
        "
        @pointerdown="down"
        @pointermove="drag"
        @pointerup="up"
        @pointercancel="up"
        @lostpointercapture="points.delete($event.pointerId)"
      >
        <img
          v-if="!error"
          :key="current.src + ':' + retry"
          ref="img"
          :src="current.src"
          alt="分享图片"
          draggable="false"
          :style="{
            width: width + 'px',
            height: height + 'px',
            visibility: ready ? 'visible' : 'hidden',
            transform:
              'translate(' +
              x +
              'px,' +
              y +
              'px) rotate(' +
              rotation +
              'deg) scale(' +
              z +
              ')',
          }"
          @load="
            ready = true;
            fit();
          "
          @error="error = true"
          @dblclick="
            zoom(z > 1 ? 1 : 2.5, { x: $event.clientX, y: $event.clientY })
          "
        />
      </div>
      <button
        v-if="error"
        class="retry"
        @click="
          error = false;
          retry++;
        "
      >
        图片加载失败 · 重试
      </button>
      <LoaderCircle
        v-else-if="!ready"
        class="animate-spin"
        aria-label="正在读取图片"
      />
      <template v-if="images.length > 1">
        <button
          class="prev"
          aria-label="上一张"
          :disabled="!index"
          @click="move(-1)"
        >
          <ChevronLeft />
        </button>
        <button
          class="next"
          aria-label="下一张"
          :disabled="index === images.length - 1"
          @click="move(1)"
        >
          <ChevronRight />
        </button>
      </template>
    </div>
    <div class="tools">
      <button :disabled="z <= 1" aria-label="缩小" @click="zoom(z / 1.4)">
        <ZoomOut />
      </button>
      <button class="ratio" title="恢复适应大小" @click="fit">
        {{ Math.round(z * 100) }}%
      </button>
      <button :disabled="z >= 8" aria-label="放大" @click="zoom(z * 1.4)">
        <ZoomIn />
      </button>
      <button title="适应窗口" aria-label="适应窗口" @click="fit">
        <Scan />
      </button>
      <button
        title="向右旋转"
        aria-label="向右旋转"
        @click="
          rotation += 90;
          fit();
        "
      >
        <RotateCw />
      </button>
    </div>
  </dialog>
</template>
<style scoped>
dialog[open] {
  position: fixed;
  inset: 0;
  margin: 0;
  padding: env(safe-area-inset-top) 0 env(safe-area-inset-bottom);
  width: 100%;
  height: 100dvh;
  max-width: none;
  max-height: none;
  background: #0a101cfa;
  color: #fff;
  border: 0;
  border-radius: 0;
  display: grid;
  grid-template-rows: auto minmax(0, 1fr) auto;
  overflow: hidden;
}
dialog::backdrop {
  background: #09101c;
}
.head,
.tools {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 16px;
  font-size: 14px;
}
.head span {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.head small {
  background: transparent;
  font-weight: 500;
  margin-right: auto;
  color: #bac6da;
  white-space: nowrap;
  padding: 0 10px;
}
button,
a {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  flex: none;
  border-radius: 50%;
  color: inherit;
  cursor: pointer;
}
button:hover,
a:hover {
  background: #ffffff21;
}
button:disabled {
  opacity: 0.32;
  cursor: default;
}
svg {
  width: 20px;
  height: 20px;
}
.surface-area,
.stage {
  display: grid;
  place-items: center;
  position: relative;
  overflow: hidden;
}
.stage {
  position: absolute;
  inset: 0;
  touch-action: none;
  user-select: none;
}
.stage img {
  max-width: none;
  max-height: none;
  cursor: zoom-in;
}
.magnified img {
  cursor: grab;
}
.magnified:active img {
  cursor: grabbing;
}
.prev,
.next {
  position: absolute;
  top: calc(50% - 20px);
  background: #101827a8;
}
.prev {
  left: 10px;
}
.next {
  right: 10px;
}
.tools {
  margin: 12px auto 16px;
  padding: 4px 8px;
  border: 1px solid #ffffff1a;
  background: #ffffff0e;
  border-radius: 30px;
}
.retry,
.ratio {
  width: auto;
  min-width: 60px;
  border-radius: 12px;
  padding: 0 8px;
  font-variant-numeric: tabular-nums;
}
</style>
