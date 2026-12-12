<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, watch } from "vue";
import {
  Lightbulb,
  LightbulbOff,
  Expand,
  CameraOff,
  Video,
} from "lucide-vue-next";
import CameraViewer from "./CameraViewer.vue";
import PrinterArt from "./PrinterArt.vue";
import { pictures, videoStream } from "./live";
const props = defineProps<{
  id: string;
  online: boolean;
  demo: boolean;
  stream?: "mjpeg" | "fmp4";
  openFrame?: boolean;
  resolution?: string;
  lights?: { chamber_light?: string; work_light?: string };
}>();
const src = ref(""),
  ready = ref(false),
  error = ref(""),
  frame = ref<HTMLElement>();
const dialog = ref<InstanceType<typeof CameraViewer>>(),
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
            props.stream === "fmp4" ? "video/mp4" : "application/octet-stream",
        },
      },
    );
    if (!response.ok || !response.body || c.signal.aborted) throw Error();
    if (props.stream === "fmp4") {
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
  if (!el || !screen || !dialog.value?.isOpen()) return;
  if (ready.value && el.readyState >= 2) {
    if (screen.width !== el.videoWidth || screen.height !== el.videoHeight) {
      screen.width = el.videoWidth;
      screen.height = el.videoHeight;
    }
    screen.getContext("2d")?.drawImage(el, 0, 0);
  }
  animation = requestAnimationFrame(mirror);
}
function enlarge(event: MouseEvent) {
  if (!frame.value) return;
  // A pointer click in WebKit need not focus the button. Give the native
  // dialog the correct return target for both the frame and its toolbar.
  if (event.currentTarget instanceof HTMLElement)
    event.currentTarget.focus({ preventScroll: true });
  dialog.value?.show(frame.value);
  cancelAnimationFrame(animation);
  mirror();
}
</script>
<template>
  <section class="camera">
    <div class="camera-toolbar">
      <h3><Video />现场画面</h3>
      <span v-if="demo">示意图</span>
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
    <button
      ref="frame"
      class="frame"
      :class="{ demo, wide: stream === 'fmp4' }"
      :aria-label="ready || demo ? '放大现场画面' : undefined"
      @click="enlarge"
      :disabled="!ready && !demo"
    >
      <PrinterArt v-if="demo" :openFrame="openFrame" />
      <video
        v-else-if="stream === 'fmp4'"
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
    <CameraViewer
      ref="dialog"
      :message="
        demo
          ? '模拟画面'
          : !online
            ? '设备未连接'
            : ready
              ? ''
              : error || '正在连接摄像头…'
      "
    >
      <PrinterArt v-if="demo" :openFrame="openFrame" />
      <canvas
        v-else-if="stream === 'fmp4'"
        v-show="ready"
        ref="canvas"
        aria-label="放大现场画面"
      />
      <img v-else-if="src" :src="src" alt="放大现场画面" />
    </CameraViewer>
  </section>
</template>
<style scoped>
.camera {
  position: relative;
  overflow: hidden;
  padding: 0;
  container-type: inline-size;
  background: #0c1421;
}
.camera-toolbar,
.camera-meta,
.camera-meta span,
h3,
.frame span {
  display: flex;
  align-items: center;
  gap: 0.45rem;
}
.camera-toolbar {
  position: absolute;
  inset: 0 0 auto;
  z-index: 1;
  flex-wrap: wrap;
  padding: 0.92rem 1rem 1.9rem var(--inset);
  color: #fff;
  font-size: 0.76rem;
  background: linear-gradient(#050b10bd, #050b1070 55%, transparent);
  text-shadow: 0 1px 3px #0008;
  pointer-events: none;
}
h3 {
  font-size: 0.96rem;
  font-weight: 590;
  letter-spacing: 0;
}
.camera-meta {
  gap: 0.88rem;
  flex-wrap: wrap;
}
.camera-meta span {
  gap: 0.28rem;
  white-space: nowrap;
}
.camera-meta svg {
  width: 0.92rem;
  height: 0.92rem;
}
.lit svg {
  color: #ffda7c;
  fill: #ffda7c55;
}
.camera-toolbar .icon {
  color: white;
  pointer-events: auto;
  border-radius: 50%;
  width: 2.25rem;
  height: 2.25rem;
  margin-inline-start: 0.28rem;
  background: #ffffff20;
  box-shadow: inset 0 0 0 1px #ffffff30;
  backdrop-filter: blur(16px);
}
.camera-toolbar .icon.push {
  margin-left: auto;
}
.camera-toolbar .icon:hover {
  background: #ffffff40;
}
.frame {
  display: grid;
  width: 100%;
  aspect-ratio: 64/45;
  place-items: center;
  color: #e0e9f5;
  position: relative;
  cursor: zoom-in;
}
.frame.wide {
  aspect-ratio: 16/9;
}
.frame:disabled {
  opacity: 1;
  cursor: default;
}
.frame:focus-visible {
  outline-offset: -4px;
}
.frame video,
.frame img,
.frame > svg {
  width: 100%;
  height: 100%;
  position: absolute;
  inset: 0;
  object-fit: contain;
}
.demo {
  background: radial-gradient(
    ellipse at 50% 46%,
    #3a536e,
    #162538 68%,
    #0f1b2d
  );
}
.frame > svg {
  width: 50%;
  height: 74%;
  margin: auto;
  top: 7%;
  filter: drop-shadow(0 18px 18px #030a1c80);
}
@container (max-width:470px) {
  .camera-toolbar {
    display: grid;
    grid-template-columns: auto 1fr auto;
    padding: 0.65rem 0.92rem 1.85rem;
    gap: 0.22rem 0.45rem;
  }
  .camera-toolbar .icon {
    grid-area: 1/3/3/4;
    margin-left: auto;
    width: 2.35rem;
    height: 2.35rem;
  }
  .camera-meta:not(:empty) {
    grid-area: 2/1/3/3;
    width: 100%;
    gap: 0.4rem 0.8rem;
    font-size: 0.72rem;
  }
  .frame > svg {
    top: 18%;
    height: 68%;
  }
}
@container (max-width: 320px) {
  .camera-toolbar {
    padding-inline: 0.6875rem;
  }
  .camera-meta:not(:empty) {
    column-gap: 0.4rem;
  }
}
@media (prefers-reduced-transparency: reduce), (prefers-contrast: more) {
  .camera-toolbar {
    position: static;
    background: #0c1421;
    padding-block: 0.5rem;
  }
  .camera-toolbar .icon {
    backdrop-filter: none;
    background: #293d57;
  }
}
</style>
