<script setup lang="ts">
import { address, route } from "./mesh";

import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Feather, Gauge, LoaderCircle, Rabbit, Rocket } from "lucide-vue-next";
const props = defineProps<{
  id: string;
  jobId: string;
  mode: string;
  demo: boolean;
}>();
const modes = [
  { name: "静音", value: 50, icon: Feather },
  { name: "标准", value: 100, icon: Gauge },
  { name: "运动", value: 124, icon: Rabbit },
  { name: "狂暴", value: 166, icon: Rocket },
];
const current = computed(() => modes.findIndex((m) => m.name === props.mode));
const preview = ref<number | null>(null);
const target = ref<number | null>(null);
const error = ref("");
const selected = computed(() => preview.value ?? target.value ?? current.value);
const disabled = computed(
  () => props.demo || target.value !== null || current.value < 0,
);
let timer: number | undefined,
  request: AbortController | undefined,
  pointer: number | undefined;
function reset(message = "") {
  clearTimeout(timer);
  request?.abort();
  request = undefined;
  pointer = undefined;
  preview.value = target.value = null;
  error.value = message;
}
watch(
  () => [props.mode, props.demo],
  () => reset(),
);
onBeforeUnmount(() => reset());
async function send(index: number) {
  if (disabled.value || index === current.value || !modes[index]) return;
  const controller = (request = new AbortController());
  target.value = index;
  error.value = "";
  timer = window.setTimeout(() => reset("设备未确认，请核对打印速度"), 10000);
  try {
    const response = await fetch(route(props.id, "/manage/speed"), {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({
        id: address(props.id).id,
        jobId: props.jobId,
        level: index + 1,
        previous: current.value + 1,
      }),
      signal: controller.signal,
    });
    if (request === controller && !response.ok)
      reset(
        response.status === 403
          ? "当前连接没有控制权限"
          : "未能切换，请核对当前任务和速度",
      );
  } catch {
    if (request === controller) reset("连接中断，请核对打印速度");
  }
}
function at(e: PointerEvent) {
  const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
  return Math.max(
    0,
    Math.min(3, Math.floor(((e.clientX - r.left) * 4) / r.width)),
  );
}
function begin(e: PointerEvent) {
  if (disabled.value || e.button !== 0 || !e.isPrimary || pointer !== undefined)
    return;
  const el = e.currentTarget as HTMLElement;
  el.setPointerCapture(e.pointerId);
  pointer = e.pointerId;
  preview.value = at(e);
}
function end(e: PointerEvent) {
  if (pointer !== e.pointerId) return;
  pointer = undefined;
  preview.value = null;
  if (e.type === "pointerup") send(at(e));
}
function key(e: KeyboardEvent) {
  const actions: Record<string, number> = {
    ArrowRight: 1,
    ArrowUp: 1,
    ArrowLeft: -1,
    ArrowDown: -1,
    Home: -4,
    End: 4,
  };
  if (!Object.hasOwn(actions, e.key)) return;
  e.preventDefault();
  if (!e.repeat && pointer === undefined)
    send(Math.max(0, Math.min(3, current.value + actions[e.key])));
}
</script>
<template>
  <div v-if="current >= 0" class="speed-control">
    <div
      class="speed-selector"
      role="slider"
      aria-label="打印速度"
      :tabindex="demo ? -1 : 0"
      aria-valuemin="1"
      aria-valuemax="4"
      :aria-valuenow="current + 1"
      :aria-valuetext="mode + ' ' + modes[current].value + '%'"
      :aria-disabled="disabled"
      :aria-busy="target !== null"
      @pointerdown="begin"
      @pointermove="pointer === $event.pointerId && (preview = at($event))"
      @pointerup="end"
      @pointercancel="end"
      @lostpointercapture="end"
      @keydown="key"
    >
      <span class="speed-track"
        ><span
          class="thumb"
          :style="{ transform: 'translateX(' + selected * 100 + '%)' }"
      /></span>
      <span
        v-for="(item, i) in modes"
        :key="item.name"
        class="stop"
        :class="{ chosen: i === selected }"
        :title="item.name + ' ' + item.value + '%'"
      >
        <span class="symbol" aria-hidden="true">
          <LoaderCircle v-if="target === i" class="spin" :size="21" />
          <component v-else :is="item.icon" :size="21" />
        </span>
        <span class="caption">{{ item.name }} {{ item.value }}%</span>
      </span>
    </div>
    <div role="status">{{ error }}</div>
  </div>
</template>
<style scoped>
.speed-control {
  grid-column: 1/-1;
  min-width: 0;
}
.speed-selector {
  position: relative;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  cursor: pointer;
  user-select: none;
  -webkit-user-select: none;
  touch-action: pan-y;
  outline: none;
  -webkit-tap-highlight-color: transparent;
}
.speed-selector[aria-disabled="true"] {
  cursor: default;
}
.speed-selector[aria-busy="true"] {
  cursor: wait;
}
.speed-selector:focus-visible .speed-track {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.speed-track {
  position: absolute;
  inset: 0 0 auto;
  height: 46px;
  border-radius: 24px;
  background: color-mix(in srgb, var(--sub) 13%, var(--bg));
  display: flex;
  align-items: center;
  pointer-events: none;
}
.thumb {
  width: 25%;
  height: 38px;
  transition: transform 0.24s cubic-bezier(0.2, 0.8, 0.22, 1);
}
.thumb::after {
  content: "";
  display: block;
  height: 100%;
  margin: 0 4px;
  border-radius: 21px;
  background: #fff;
  box-shadow:
    0 1px 4px #12203b22,
    0 0 0 1px #19315408;
}
.dark .thumb::after {
  background: #e7ebf2;
}
.stop {
  display: grid;
  position: relative;
  justify-items: center;
  color: var(--sub);
  gap: 5px;
  pointer-events: none;
}
.symbol {
  display: grid;
  place-items: center;
  height: 46px;
  transition: color 0.18s;
}
.chosen .symbol {
  color: #194caf;
}
.chosen .caption {
  color: var(--accent);
  font-weight: 600;
}
.caption {
  font-size: 12px;
  line-height: 1.3;
  white-space: nowrap;
}
[role="status"]:not(:empty) {
  text-align: center;
  margin-top: 6px;
  font-size: 12px;
  color: var(--danger);
}
@container (max-width:295px) {
  .caption {
    font-size: 11px;
  }
}
@media (prefers-reduced-motion: reduce) {
  .thumb,
  .symbol {
    transition: none;
  }
}
</style>
