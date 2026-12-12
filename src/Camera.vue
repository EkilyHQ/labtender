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
let timer: number, controller: AbortController | undefined;
function suspend() {
  window.clearTimeout(timer);
  controller?.abort();
  controller = undefined;
  busy.value = false;
}
async function refresh(manual = false) {
  if (document.hidden || !props.online || busy.value || props.demo) return;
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
      <span class="muted push">{{
        demo ? "示意图" : stamp ? "采集于 " + stamp : "每 5 秒刷新"
      }}</span>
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
