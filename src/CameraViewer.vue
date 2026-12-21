<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { onBeforeUnmount, ref } from "vue";
import { X, ZoomIn, ZoomOut } from "@lucide/vue";
import { Spring, useMotionFrame, reducedMotion } from "./spring";

defineProps<{ message: string }>();
const dialog = ref<HTMLDialogElement>();
const media = ref<HTMLElement>();
const zoom = ref(1);
const x = new Spring(0),
  y = new Spring(0),
  scale = new Spring(1);
const clamp = (v: number, max: number) => Math.min(max, Math.max(-max, v));
const limit = (v: number) => Math.max(1, Math.min(5, v));
let target = { x: 0, y: 0, scale: 1 };
let width = 0,
  height = 0,
  viewportWidth = 0,
  viewportHeight = 0;

// Pan within the actual picture, excluding the letterbox on tall phones.
function measure() {
  viewportWidth = dialog.value!.clientWidth;
  viewportHeight = dialog.value!.clientHeight;
  const image = media.value?.firstElementChild;
  let ratio = viewportWidth / viewportHeight;
  if (image instanceof HTMLImageElement && image.naturalHeight)
    ratio = image.naturalWidth / image.naturalHeight;
  if (image instanceof HTMLCanvasElement && image.height)
    ratio = image.width / image.height;
  if (image instanceof SVGSVGElement)
    ratio = image.viewBox.baseVal.width / image.viewBox.baseVal.height;
  width = Math.min(viewportWidth, viewportHeight * ratio);
  height = width / ratio;
}
function bound(dx: number, dy: number, s: number) {
  return {
    x: clamp(dx, Math.max(0, width * s - viewportWidth) / 2),
    y: clamp(dy, Math.max(0, height * s - viewportHeight) / 2),
    scale: s,
  };
}
function paint() {
  zoom.value = scale.value;
  media.value!.style.transform = `translate3d(${x.value}px,${y.value}px,0) scale(${scale.value})`;
}
const glide = useMotionFrame((dt) => {
  const a = x.step(target.x, dt),
    b = y.step(target.y, dt),
    c = scale.step(target.scale, dt);
  paint();
  return a && b && c;
});
function reset() {
  points.clear();
  glide.stop();
  for (const axis of [x, y, scale]) {
    axis.velocity = 0;
    axis.value = axis === scale ? 1 : 0;
  }
  target = { x: 0, y: 0, scale: 1 };
  paint();
}
function magnify(amount: number, px = 0, py = 0) {
  if (points.size) return;
  measure();
  const next = limit(amount);
  const ratio = next / target.scale;
  target = bound(
    px + (target.x - px) * ratio,
    py + (target.y - py) * ratio,
    next,
  );
  glide.start();
}
function keyZoom(e: KeyboardEvent) {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === "+" || e.key === "=") magnify(target.scale + 0.5);
  else if (e.key === "-") magnify(target.scale - 0.5);
  else if (e.key === "0") magnify(1);
  else return;
  e.preventDefault();
}
function wheel(e: WheelEvent) {
  const delta = e.deltaY * (e.deltaMode === 1 ? 16 : 1);
  magnify(
    target.scale * Math.exp(-clamp(delta, 120) * 0.003),
    e.clientX - innerWidth / 2,
    e.clientY - innerHeight / 2,
  );
}
type Point = { x: number; y: number };
const points = new Map<number, Point>();
let lastTime = 0;
function center() {
  const [a, b = a] = points.values();
  return {
    x: (a.x + b.x - innerWidth) / 2,
    y: (a.y + b.y - innerHeight) / 2,
    span: Math.hypot(a.x - b.x, a.y - b.y),
  };
}
function grab(e: PointerEvent) {
  if (e.button !== 0 || points.size >= 2) return;
  const el = e.currentTarget as HTMLElement;
  el.setPointerCapture(e.pointerId);
  glide.stop();
  measure();
  points.set(e.pointerId, { x: e.clientX, y: e.clientY });
  x.velocity = y.velocity = scale.velocity = 0;
  lastTime = e.timeStamp;
}
function move(e: PointerEvent) {
  if (!points.has(e.pointerId)) return;
  const before = center();
  points.set(e.pointerId, { x: e.clientX, y: e.clientY });
  const now = center();
  const next = limit(
    scale.value * (before.span > 0 ? now.span / before.span : 1),
  );
  const ratio = next / scale.value;
  const dx = now.x + (x.value - before.x) * ratio;
  const dy = now.y + (y.value - before.y) * ratio;
  const position = bound(dx, dy, next);
  const dt = Math.max(0.008, (e.timeStamp - lastTime) / 1000);
  lastTime = e.timeStamp;
  x.velocity = clamp((position.x - x.value) / dt, 2500);
  y.velocity = clamp((position.y - y.value) / dt, 2500);
  x.value = position.x;
  y.value = position.y;
  scale.value = next;
  paint();
}
function release(e: PointerEvent) {
  if (!points.delete(e.pointerId)) return;
  if (
    points.size ||
    e.type !== "pointerup" ||
    e.timeStamp - lastTime > 70 ||
    reducedMotion()
  )
    x.velocity = y.velocity = 0;
  if (points.size) return;
  target = bound(
    x.value + x.velocity * 0.12,
    y.value + y.velocity * 0.12,
    scale.value,
  );
  if (target.x === x.value) x.velocity = 0;
  if (target.y === y.value) y.velocity = 0;
  glide.start();
}

let opening: Animation | undefined;
function resize() {
  if (opening?.playbackRate === -1) return;
  opening?.cancel();
  opening = undefined;
  reset();
}
function show(source: HTMLElement) {
  const el = dialog.value!;
  if (el.open) return;
  const rect = source.getBoundingClientRect();
  el.showModal();
  reset();
  window.addEventListener("resize", resize);
  if (reducedMotion()) return;
  const dx = rect.left + (rect.width - el.clientWidth) / 2;
  const dy = rect.top + (rect.height - el.clientHeight) / 2;
  const fit = Math.min(
    rect.width / el.clientWidth,
    rect.height / el.clientHeight,
  );
  const start = `translate(${dx}px,${dy}px) scale(${fit})`;
  opening = el.animate(
    [
      { transform: start, borderRadius: "18px" },
      { transform: "none", borderRadius: "0" },
    ],
    { duration: 340, easing: "cubic-bezier(.2,.75,.2,1)", fill: "both" },
  );
}
function close() {
  const el = dialog.value!;
  if (!el.open) return;
  function finish() {
    opening?.cancel();
    opening = undefined;
    points.clear();
    window.removeEventListener("resize", resize);
    glide.stop();
    el.close();
  }
  if (!opening || reducedMotion() || opening.currentTime === 0) return finish();
  if (opening.playbackRate < 0) return;
  if (opening.playState === "finished")
    opening.effect?.updateTiming({ easing: "cubic-bezier(.7,0,.8,.3)" });
  opening.onfinish = finish;
  opening.reverse();
}
onBeforeUnmount(() => {
  window.removeEventListener("resize", resize);
  opening?.cancel();
});
defineExpose({ show, isOpen: () => dialog.value?.open });
</script>
<template>
  <dialog
    ref="dialog"
    class="viewer"
    aria-label="现场画面"
    @cancel.prevent="close"
    @keydown="keyZoom"
  >
    <div
      class="viewport w-full h-full overflow-hidden"
      :class="{ zoomed: zoom > 1 }"
      @wheel.prevent="wheel"
      @pointerdown="grab"
      @pointermove="move"
      @pointerup="release"
      @pointercancel="release"
      @lostpointercapture="release"
    >
      <div
        ref="media"
        class="picture w-full h-full overflow-hidden pointer-events-none"
      >
        <slot />
      </div>
    </div>
    <span class="viewer-status" v-if="message">{{ message }}</span>
    <Button
      variant="ghost"
      size="icon"
      autofocus
      class="icon close glass"
      aria-label="关闭"
      @click="close"
    >
      <X />
    </Button>
    <div class="controls glass">
      <Button
        variant="ghost"
        size="icon"
        class="icon"
        aria-label="缩小"
        :disabled="zoom <= 1"
        @click="magnify(target.scale - 0.5)"
      >
        <ZoomOut />
      </Button>
      <Button
        variant="ghost"
        size="inline"
        class="reset"
        aria-label="还原画面"
        title="还原画面"
        @click="magnify(1)"
      >
        {{ Math.round(zoom * 100) }}%
      </Button>
      <Button
        variant="ghost"
        size="icon"
        class="icon"
        aria-label="放大"
        :disabled="zoom >= 5"
        @click="magnify(target.scale + 0.5)"
      >
        <ZoomIn />
      </Button>
    </div>
  </dialog>
</template>
<style scoped>
.viewer {
  padding: 0;
  margin: 0;
  border: none;
  background: #0b111d;
  width: 100vw;
  height: 100dvh;
  max-width: none;
  max-height: none;
  overflow: hidden;
  color: white;
}
.viewer::backdrop {
  background: #0006;
}
.viewport {
  touch-action: none;
  user-select: none;
  -webkit-user-select: none;
}
.zoomed {
  cursor: grab;
}
.zoomed:active {
  cursor: grabbing;
}
.picture :deep(:is(canvas, svg, img)) {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: contain;
}
.glass,
.viewer-status {
  position: absolute;
  background: #111b2dc7;
  border-radius: 2rem;
  box-shadow:
    inset 0 0 0 1px #ffffff26,
    0 3px 10px #0002;
  backdrop-filter: blur(20px) saturate(1.35);
}
.viewer-status,
.close {
  top: max(1rem, env(safe-area-inset-top));
}
.viewer-status {
  left: max(1rem, env(safe-area-inset-left));
  font-size: 0.8rem;
  padding: 0.65rem 1rem;
}
.close {
  right: max(1rem, env(safe-area-inset-right));
}
.controls {
  display: flex;
  align-items: center;
  bottom: max(1rem, env(safe-area-inset-bottom));
  left: 50%;
  transform: translateX(-50%);
  padding: 3px;
}
.viewer .icon {
  color: inherit;
  width: 44px;
  height: 44px;
  border-radius: 50%;
}
.reset {
  text-align: center;
  min-width: 4.5rem;
  height: 44px;
  border-radius: 2rem;
  font-weight: 550;
  font-size: 0.9rem;
}
.viewer button:enabled:hover {
  background-color: #32405b;
}
@media (prefers-reduced-transparency: reduce), (prefers-contrast: more) {
  .glass,
  .viewer-status {
    backdrop-filter: none;
    background: #121d30;
    outline: 1px solid white;
  }
}
</style>
