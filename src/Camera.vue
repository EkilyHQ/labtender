<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, watch } from "vue";
import {
  Expand,
  RefreshCw,
  CameraOff,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-vue-next";
import PrinterArt from "./PrinterArt.vue";
const props = defineProps<{
  id: string;
  online: boolean;
  demo: boolean;
  model: string;
}>();
const src = ref(""),
  stamp = ref(""),
  busy = ref(false),
  error = ref(false),
  zoom = ref(1);
const dialog = ref<HTMLDialogElement>();
const preference = "labtender.camera.autoRefresh";
const auto = ref(localStorage.getItem(preference) !== "off");
function toggleAuto() {
  auto.value = !auto.value;
  if (auto.value) refresh();
  else suspend();
  localStorage.setItem(preference, auto.value ? "on" : "off");
}
let timer: number, controller: AbortController | undefined;
function suspend() {
  window.clearTimeout(timer);
  controller?.abort();
  controller = undefined;
  busy.value = false;
}
async function refresh(manual = false) {
  if (
    (!manual && !auto.value) ||
    document.hidden ||
    !props.online ||
    busy.value ||
    props.demo
  )
    return;
  suspend();
  busy.value = true;
  const c = (controller = new AbortController());
  const timeout = window.setTimeout(() => c.abort(), 22000);
  const start = performance.now();
  try {
    const r = await fetch(
      "/api/v1/devices/" +
        encodeURIComponent(props.id) +
        "/snapshot?manual=" +
        manual,
      { signal: c.signal, cache: "no-store" },
    );
    if (!r.ok) throw Error();
    const blob = await r.blob();
    if (controller !== c) return;
    const url = URL.createObjectURL(blob);
    const img = new Image();
    img.src = url;
    try {
      await img.decode();
    } catch (e) {
      URL.revokeObjectURL(url);
      throw e;
    }
    if (controller !== c) {
      URL.revokeObjectURL(url);
      return;
    }
    if (src.value) URL.revokeObjectURL(src.value);
    src.value = url;
    stamp.value = new Date(
      Number(r.headers.get("X-Captured-At")) * 1000,
    ).toLocaleTimeString("zh-CN", { hour12: false });
    error.value = false;
  } catch {
    if (controller === c) error.value = true;
  } finally {
    clearTimeout(timeout);
    if (controller === c) {
      busy.value = false;
      if (auto.value)
        timer = window.setTimeout(
          () => refresh(),
          Math.max(500, 5000 - (performance.now() - start)),
        );
    }
  }
}
function visibility() {
  if (document.hidden) suspend();
  else refresh();
}
onMounted(() => {
  document.addEventListener("visibilitychange", visibility);
  refresh();
});
watch(
  () => props.online,
  (v) => {
    if (v) refresh();
    else suspend();
  },
);
onBeforeUnmount(() => {
  suspend();
  document.removeEventListener("visibilitychange", visibility);
  if (src.value) URL.revokeObjectURL(src.value);
});
function enlarge() {
  zoom.value = 1;
  dialog.value?.showModal();
}
</script>
<template>
  <section class="camera">
    <div class="row">
      <h3>现场画面</h3>
      <button
        type="button"
        class="auto"
        role="switch"
        aria-label="自动刷新"
        :aria-checked="auto"
        @click="toggleAuto"
      >
        <span class="toggle"></span>自动刷新
      </button>
      <span class="muted push stamp"
        ><template v-if="stamp"
          ><span class="prefix">采集于 </span>{{ stamp }}</template
        ><template v-else>{{
          demo ? "示意图" : auto ? "每 5 秒刷新" : "手动刷新"
        }}</template></span
      >
      <button
        class="icon"
        title="刷新画面"
        :disabled="busy || !online || demo"
        @click="refresh(true)"
      >
        <RefreshCw :class="{ spin: busy }" />
      </button>
      <button
        class="icon"
        title="全屏查看"
        :disabled="!src && !demo"
        @click="enlarge"
      >
        <Expand />
      </button>
    </div>
    <button class="frame" @click="enlarge" :disabled="!src && !demo">
      <PrinterArt v-if="demo" :openFrame="model === 'A1'" />
      <img v-else-if="src" :src="src" alt="打印机现场" />
      <span v-else
        ><CameraOff v-if="error || !online" />{{
          !online
            ? "设备未连接"
            : error
              ? "暂时无法获取画面"
              : !auto && !busy
                ? "点击刷新按钮获取画面"
                : "正在连接摄像头…"
        }}</span
      >
      <strong v-if="src && (error || !online)">画面未更新 · {{ stamp }}</strong>
    </button>
    <dialog ref="dialog" class="viewer">
      <div class="row">
        <span>{{
          demo
            ? "模拟画面"
            : (error || !online ? "画面未更新 · " : "采集于 ") + stamp
        }}</span><button
          class="icon push"
          aria-label="缩小"
          @click="zoom = Math.max(1, zoom - 0.5)"
        >
          <ZoomOut /></button
        ><button
          class="icon"
          aria-label="放大"
          @click="zoom = Math.min(4, zoom + 0.5)"
        >
          <ZoomIn /></button
        ><button class="icon" aria-label="关闭" @click="dialog?.close()">
          <X />
        </button>
      </div>
      <div class="viewport">
        <div :style="{ width: zoom * 100 + '%', height: zoom * 100 + '%' }">
          <PrinterArt v-if="demo" :openFrame="model === 'A1'" /><img
            v-else
            :src="src"
            alt="放大现场画面"
          />
        </div>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.camera {
  container-type: inline-size;
}
.auto {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  margin-left: 12px;
  min-height: 34px;
  color: var(--sub);
  font-size: 13px;
  white-space: nowrap;
}
.toggle {
  display: block;
  position: relative;
  width: 32px;
  height: 18px;
  border-radius: 18px;
  background: #879492;
  transition: background 0.15s;
}
.toggle::before {
  content: "";
  position: absolute;
  left: 2px;
  top: 2px;
  border-radius: 50%;
  background: white;
  width: 14px;
  height: 14px;
  transition: transform 0.15s;
}
.auto[aria-checked="true"] .toggle {
  background: #16805f;
}
.auto[aria-checked="true"] .toggle::before {
  transform: translateX(14px);
}
.auto:focus-visible {
  outline: 2px solid var(--green);
  outline-offset: 2px;
}
.stamp {
  white-space: nowrap;
}
@container (max-width:405px) {
  .camera > .row {
    padding-inline: 8px;
    gap: 4px;
  }
  .auto {
    margin-left: 4px;
    gap: 5px;
    font-size: 12px;
  }
  .stamp {
    font-size: 12px;
  }
}
@container (max-width:355px) {
  .prefix {
    display: none;
  }
  .camera > .row {
    gap: 3px;
  }
  .camera > .row .icon {
    width: 28px;
  }
}
@media (prefers-reduced-motion: reduce) {
  .toggle,
  .toggle::before {
    transition: none;
  }
}
</style>
