<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from "vue";
import { Lightbulb, LightbulbOff, LoaderCircle } from "lucide-vue-next";
const props = defineProps<{
  id: string;
  mode: string;
  online: boolean;
  demo: boolean;
}>();
const on = computed(() => props.mode === "开");
const target = ref<boolean | null>(null);
const error = ref("");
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
  if (
    target.value !== null ||
    props.demo ||
    !props.online ||
    !["开", "关"].includes(props.mode)
  )
    return;
  const controller = (request = new AbortController());
  error.value = "";
  target.value = !on.value;
  timer = window.setTimeout(() => finish("设备未确认，请核对灯光状态"), 10000);
  try {
    const res = await fetch("/manage/light", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({ id: props.id, on: target.value }),
      signal: controller.signal,
    });
    if (request === controller && !res.ok)
      finish(
        res.status === 403 ? "当前连接没有控制权限" : "未能切换，请稍后重试",
      );
  } catch {
    if (request === controller) finish("连接中断，请核对灯光状态");
  }
}
</script>
<template>
  <button
    class="light-tile"
    role="switch"
    aria-label="机内灯"
    :aria-checked="on"
    :aria-busy="target !== null"
    :disabled="
      demo || !online || target !== null || !['开', '关'].includes(mode)
    "
    @click="toggle"
  >
    <span class="lamp"
      ><LoaderCircle v-if="target !== null" class="spin" /><Lightbulb
        v-else-if="on" /><LightbulbOff v-else
    /></span>
    <span class="copy"
      >机内灯<small aria-live="polite" :class="{ failed: !!error }">{{
        error ||
        (target !== null
          ? "等待设备确认…"
          : demo
            ? "模拟 · " + mode
            : !online
              ? "离线"
              : mode)
      }}</small></span
    >
    <span class="switch" aria-hidden="true"></span>
  </button>
</template>
<style scoped>
.light-tile {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  padding: 12px 16px;
  text-align: left;
  border-radius: var(--panel-radius);
  background: var(--card);
  border: 1px solid var(--line);
  color: var(--ink);
  box-shadow: var(--elevation);
  font-size: 14px;
  font-weight: 600;
}
.light-tile:disabled {
  opacity: 1;
  cursor: default;
}
.light-tile:enabled:hover {
  border-color: var(--field-focus);
}
.lamp {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border-radius: 12px;
  color: var(--sub);
  background: var(--bg);
}
[aria-checked="true"] .lamp {
  color: var(--alert);
  background: var(--amber);
}
.lamp svg {
  width: 20px;
  height: 20px;
}
small {
  display: block;
  color: var(--sub);
  font-size: 12px;
  font-weight: 400;
}
.failed {
  color: var(--danger);
}
.switch {
  margin-left: auto;
  flex: none;
  width: 38px;
  height: 22px;
  border-radius: 20px;
  background: var(--sub);
  padding: 3px;
}
.switch:before {
  display: block;
  content: "";
  width: 16px;
  height: 16px;
  background: white;
  border-radius: 50%;
  box-shadow: 0 1px 3px #0002;
}
[aria-checked="true"] .switch {
  background: var(--button);
}
[aria-checked="true"] .switch:before {
  transform: translateX(16px);
  background: var(--button-ink);
}
@media (prefers-reduced-motion: no-preference) {
  .switch:before {
    transition: transform 0.18s ease;
  }
  .switch {
    transition: background-color 0.18s;
  }
}
</style>
