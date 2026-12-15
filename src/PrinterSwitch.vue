<script setup lang="ts">
import { address, route } from "./mesh";

import { computed, ref, watch, onBeforeUnmount } from "vue";
import {
  Lightbulb,
  LightbulbOff,
  LoaderCircle,
  Volume2,
  VolumeX,
} from "lucide-vue-next";
const props = defineProps<{
  control: "light" | "sound";
  id: string;
  name: string;
  mode: string;
  online: boolean;
  demo: boolean;
}>();
const label = computed(() => (props.control === "sound" ? "提示音" : "机内灯"));
const on = computed(() => props.mode === "开");
const icon = computed(() =>
  props.control === "sound"
    ? on.value
      ? Volume2
      : VolumeX
    : on.value
      ? Lightbulb
      : LightbulbOff,
);
const target = ref<boolean | null>(null);
const error = ref("");
const disabled = computed(
  () =>
    props.demo ||
    !props.online ||
    target.value !== null ||
    !["开", "关"].includes(props.mode),
);
let timer: number | undefined, request: AbortController | undefined;
function finish(message = "") {
  clearTimeout(timer);
  request?.abort();
  request = undefined;
  target.value = null;
  error.value = message;
}
watch(
  () => [props.mode, props.online],
  () => {
    if (
      !props.online ||
      target.value === null ||
      (on.value === target.value && props.mode !== "闪烁")
    )
      finish();
  },
);
onBeforeUnmount(() => finish());
async function toggle() {
  if (disabled.value) return;
  const controller = (request = new AbortController());
  error.value = "";
  target.value = !on.value;
  timer = window.setTimeout(
    () => finish("设备未确认，请核对" + label.value + "状态"),
    10000,
  );
  try {
    const res = await fetch(route(props.id, "/manage/" + props.control), {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({ id: address(props.id).id, on: target.value }),
      signal: controller.signal,
    });
    if (request === controller && !res.ok)
      finish(
        res.status === 403 ? "当前连接没有控制权限" : "未能切换，请稍后重试",
      );
  } catch {
    if (request === controller)
      finish("连接中断，请核对" + label.value + "状态");
  }
}
</script>
<template>
  <button
    type="button"
    class="switch-tile"
    :class="control + '-tile'"
    role="switch"
    :aria-label="label"
    :aria-checked="on"
    :aria-busy="target !== null"
    :disabled="disabled"
    @click="toggle"
  >
    <span aria-hidden="true" class="lamp"
      ><LoaderCircle v-if="target !== null" class="spin" /><component
        :is="icon"
        v-else
    /></span>
    <span class="copy"
      ><span class="device-name" :title="name">{{ name }}</span
      ><strong>{{ label }}</strong
      ><span class="state" aria-live="polite" :class="{ failed: !!error }">{{
        error ||
        (target !== null
          ? "等待设备确认…"
          : demo
            ? "模拟 · " + mode
            : !online
              ? "离线"
              : mode)
      }}</span></span
    >
  </button>
</template>
<style scoped>
.switch-tile {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-width: 0;
  min-height: 70px;
  text-align: left;
  padding: 9px 12px;
  border: 1px solid var(--line);
  border-radius: 21px;
  background: color-mix(in srgb, var(--sub) 10%, var(--bg));
  color: var(--ink);
  font-size: 14px;
  line-height: 1.2;
}
.switch-tile[aria-checked="true"] {
  background: var(--card);
  box-shadow: var(--elevation);
}
.dark .switch-tile[aria-checked="true"] {
  background: #f5f6fa;
  color: #172036;
  --sub: #596070;
  --danger: #ae2637;
}
.switch-tile:disabled {
  opacity: 1;
  cursor: default;
}
.switch-tile:enabled:hover {
  box-shadow: var(--hover-elevation);
  border-color: var(--field-focus);
}
.lamp {
  display: grid;
  place-items: center;
  flex: none;
  width: 36px;
  height: 36px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--sub) 18%, transparent);
  color: var(--sub);
}
.lamp svg {
  width: 22px;
  height: 22px;
  stroke-width: 2.2;
}
[aria-checked="true"] .lamp {
  background: #ffc400;
  color: white;
}
.sound-tile[aria-checked="true"] .lamp {
  background: #2f67df;
}
.light-tile[aria-checked="true"] .lamp svg:not(.spin) {
  fill: currentColor;
}
@container (max-width:330px) {
  .switch-tile {
    padding-inline: 9px;
    gap: 7px;
    border-radius: 18px;
  }
  .lamp {
    width: 31px;
    height: 31px;
  }
  .lamp svg {
    width: 19px;
    height: 19px;
  }
}
.copy {
  display: grid;
  min-width: 0;
  gap: 1px;
}
.device-name,
.state {
  font-size: 12px;
  font-weight: 450;
  color: var(--sub);
}
.device-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
strong {
  color: inherit;
  font-size: 14px;
  font-weight: 620;
}
.failed {
  color: var(--danger);
}
@media (prefers-reduced-motion: no-preference) {
  .switch-tile,
  .lamp {
    transition:
      background-color 0.18s,
      color 0.18s,
      transform 0.15s,
      box-shadow 0.18s;
  }
  .switch-tile:enabled:active {
    transform: scale(0.96);
  }
}
</style>
