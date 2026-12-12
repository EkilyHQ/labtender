<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, watch } from "vue";
import {
  Lightbulb,
  LightbulbOff,
  Expand,
  CameraOff,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-vue-next";
import PrinterArt from "./PrinterArt.vue";
import { pictures, videoStream } from "./live";
const props = defineProps<{
  id: string;
  online: boolean;
  demo: boolean;
  model: string;
  resolution?: string;
  lights?: { chamber_light?: string; work_light?: string };
}>();
const src = ref(""),
  ready = ref(false),
  error = ref(""),
  zoom = ref(1);
const dialog = ref<HTMLDialogElement>(),
  video = ref<HTMLVideoElement>(),
  canvas = ref<HTMLCanvasElement>();
let controller: AbortController | undefined,
  retry: number,
  watchdog: number,
  animation: number;
function stop() {
  clearTimeout(retry);
  clearTimeout(watchdog);
  controller?.abort();
  controller = undefined;
  ready.value = false;
  if (src.value) URL.revokeObjectURL(src.value);
  src.value = "";
}
function arm(c: AbortController) {
  clearTimeout(watchdog);
  watchdog = window.setTimeout(() => c.abort(), 15000);
}
function playing() {
  if (!controller || controller.signal.aborted) return;
  ready.value = true;
  error.value = "";
  arm(controller);
}
async function connect() {
  stop();
  if (!props.online || document.hidden || props.demo) return;
  const c = (controller = new AbortController());
  arm(c);
  try {
    const response = await fetch(
      "/api/v1/devices/" + encodeURIComponent(props.id) + "/live",
      {
        signal: c.signal,
        cache: "no-store",
        headers: {
          Accept:
            props.model === "X2D" ? "video/mp4" : "application/octet-stream",
        },
      },
    );
    if (!response.ok || !response.body || c.signal.aborted) throw Error();
    if (props.model === "X2D") {
      await videoStream(video.value!, response.body, c.signal);
    } else {
      await pictures(response.body, async (blob) => {
        const url = URL.createObjectURL(blob);
        try {
          const image = new Image();
          image.src = url;
          await image.decode();
          c.signal.throwIfAborted();
          if (src.value) URL.revokeObjectURL(src.value);
          src.value = url;
          playing();
        } finally {
          if (src.value !== url) URL.revokeObjectURL(url);
        }
      });
    }
    throw Error();
  } catch (e) {
    if (controller !== c) return;
    stop();
    if (e instanceof Error && e.message === "unsupported") {
      error.value = "浏览器不支持 H.264 实时播放";
      return;
    }
    error.value = "画面中断，正在重连…";
    retry = window.setTimeout(connect, 2500);
  }
}
onMounted(() => {
  document.addEventListener("visibilitychange", connect);
  connect();
});
watch(() => props.online, connect);
onBeforeUnmount(() => {
  stop();
  cancelAnimationFrame(animation);
  document.removeEventListener("visibilitychange", connect);
});
function mirror() {
  const el = video.value,
    screen = canvas.value;
  if (!el || !screen || !dialog.value?.open) return;
  if (ready.value && el.readyState >= 2) {
    if (screen.width !== el.videoWidth || screen.height !== el.videoHeight) {
      screen.width = el.videoWidth;
      screen.height = el.videoHeight;
    }
    screen.getContext("2d")?.drawImage(el, 0, 0);
  }
  animation = requestAnimationFrame(mirror);
}
function enlarge() {
  zoom.value = 1;
  dialog.value?.showModal();
  cancelAnimationFrame(animation);
  mirror();
}
</script>
<template>
  <section class="camera">
    <div class="row camera-toolbar">
      <h3>现场画面</h3>
      <span class="muted" v-if="demo">示意图</span>
      <div class="camera-meta push" v-if="online">
        <template
          v-for="(label, key) in {
            chamber_light: '机内灯',
            work_light: '工作灯',
          }"
          :key="key"
        >
          <span v-if="lights?.[key]" :class="{ lit: lights[key] !== '关' }">
            <LightbulbOff v-if="lights[key] === '关'" /><Lightbulb v-else />
            {{ label }} {{ lights[key] }}
          </span>
        </template>
        <span v-if="resolution" title="相机上报分辨率">{{ resolution }}</span>
      </div>
      <button
        class="icon"
        :class="{ push: !online }"
        title="全屏查看"
        :disabled="!ready && !demo"
        @click="enlarge"
      >
        <Expand />
      </button>
    </div>
    <button class="frame" @click="enlarge" :disabled="!ready && !demo">
      <PrinterArt v-if="demo" :openFrame="model === 'A1'" />
      <video
        v-else-if="model === 'X2D'"
        ref="video"
        v-show="ready"
        muted
        autoplay
        playsinline
        aria-label="打印机现场"
        @playing="playing"
        @timeupdate="
          video && !video.paused && video.currentTime > 0 && playing()
        "
      />
      <img v-else-if="src" :src="src" alt="打印机现场" />
      <span v-if="!demo && !ready"
        ><CameraOff v-if="error || !online" />{{
          !online ? "设备未连接" : error || "正在连接摄像头…"
        }}</span
      >
    </button>
    <dialog ref="dialog" class="viewer">
      <div class="row">
        <span>{{
          demo
            ? "模拟画面"
            : !online
              ? "设备未连接"
              : ready
                ? "现场画面"
                : error || "正在连接摄像头…"
        }}</span>
        <button
          class="icon push"
          aria-label="缩小"
          @click="zoom = Math.max(1, zoom - 0.5)"
        >
          <ZoomOut />
        </button>
        <button
          class="icon"
          aria-label="放大"
          @click="zoom = Math.min(4, zoom + 0.5)"
        >
          <ZoomIn />
        </button>
        <button class="icon" aria-label="关闭" @click="dialog?.close()">
          <X />
        </button>
      </div>
      <div class="viewport">
        <div :style="{ width: zoom * 100 + '%', height: zoom * 100 + '%' }">
          <PrinterArt v-if="demo" :openFrame="model === 'A1'" />
          <canvas
            v-else-if="model === 'X2D'"
            v-show="ready"
            ref="canvas"
            aria-label="放大现场画面"
          />
          <img v-else-if="src" :src="src" alt="放大现场画面" />
        </div>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.camera-toolbar {
  flex-wrap: wrap;
}
.camera-meta {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 12px;
  color: var(--sub);
  flex-wrap: wrap;
}
.camera-meta span {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  white-space: nowrap;
}
.camera-meta svg {
  width: 15px;
  height: 15px;
}
.lit svg {
  color: var(--green);
}
.camera-toolbar {
  container-type: inline-size;
}
@container (max-width:380px) {
  .camera-meta:not(:empty) {
    order: 1;
    width: 100%;
    padding: 1px 4px 4px;
    gap: 6px 12px;
  }
  .camera-toolbar button {
    margin-left: auto;
  }
}
</style>
