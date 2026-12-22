<script setup lang="ts">
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { deviceUrl } from "./mesh";

import { logHealth, useDelayed } from "./studioHealth";
import { computed, onMounted, onBeforeUnmount, ref, watch } from "vue";
import { Expand, CameraOff, Video } from "@lucide/vue";
import CameraViewer from "./CameraViewer.vue";
import PrinterArt from "./PrinterArt.vue";
import { pictures, videoStream } from "./live";
const props = defineProps<{
  id: string;
  via?: string;
  online: boolean;
  demo: boolean;
  stream?: "mjpeg" | "fmp4";
  openFrame?: boolean;
  resolution?: string;
}>();
const src = ref(""),
  frozen = ref(""),
  lastFrame = ref(0),
  ready = ref(false),
  delayed = ref(false),
  error = ref(""),
  frame = ref<HTMLElement>();
const dialog = ref<InstanceType<typeof CameraViewer>>(),
  video = ref<HTMLVideoElement>(),
  canvas = ref<HTMLCanvasElement>();
let controller: AbortController | undefined,
  misses = 0,
  retry: number,
  watchdog: number,
  delayNotice: number,
  animation: number;
const picture = computed(() => src.value || frozen.value);
const hasFrame = computed(() => ready.value || !!picture.value);
const longWait = useDelayed(() => !hasFrame.value && !props.demo, 3000);
const notice = computed(() => {
  if (props.demo) return "模拟画面";
  if (hasFrame.value) {
    if (ready.value && !delayed.value && props.online) return "";
    const stamp = new Date(lastFrame.value);
    return (
      "最后画面 · " +
      stamp.toLocaleString("zh-CN", {
        month: "numeric",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hourCycle: "h23",
      })
    );
  }
  return (
    error.value ||
    (longWait.value ? (props.online ? "正在获取画面…" : "画面暂不可用") : "")
  );
});
// The decoder releases its buffer on detachment. Keep just one frame in
// memory, once per interruption, never on a permissions or device change.
function freezeVideo() {
  const el = video.value;
  if (
    !ready.value ||
    !el ||
    el.readyState < 2 ||
    !el.videoWidth ||
    frozen.value
  )
    return;
  try {
    const still = document.createElement("canvas");
    still.width = el.videoWidth;
    still.height = el.videoHeight;
    const ctx = still.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(el, 0, 0);
    frozen.value = still.toDataURL("image/jpeg", 0.9);
  } catch {
    // A browser that disallows frame capture must fall back to a placeholder.
  }
}
function forget() {
  if (src.value) URL.revokeObjectURL(src.value);
  src.value = frozen.value = "";
  lastFrame.value = 0;
  if (canvas.value) canvas.value.width = 0;
}
function suspend() {
  stop(false);
  forget();
  error.value = "";
}
function stop(retain = true) {
  if (retain) freezeVideo();
  clearTimeout(retry);
  clearTimeout(watchdog);
  clearTimeout(delayNotice);
  controller?.abort();
  controller = undefined;
  ready.value = false;
  delayed.value = false;
}
function arm(c: AbortController) {
  clearTimeout(watchdog);
  clearTimeout(delayNotice);
  // The reduced-bandwidth MJPEG stream intentionally spaces frames by 9 s.
  if (ready.value)
    delayNotice = window.setTimeout(() => {
      delayed.value = true;
    }, 14000);
  watchdog = window.setTimeout(
    () => c.abort(),
    props.id.startsWith("@") ? 26000 : 18000,
  );
}
function playing() {
  if (!controller || controller.signal.aborted) return;
  if (
    props.stream === "fmp4" &&
    (!video.value?.getAttribute("src") || video.value.readyState < 2)
  )
    return;
  if (misses || delayed.value) logHealth("现场画面", "已恢复播放");
  lastFrame.value = Date.now();
  frozen.value = "";
  ready.value = true;
  delayed.value = false;
  misses = 0;
  error.value = "";
  arm(controller);
}
async function connect() {
  if (document.hidden || props.demo) return suspend();
  stop();
  if (!props.online) return;
  const c = (controller = new AbortController());
  arm(c);
  try {
    const network = (
      navigator as Navigator & {
        connection?: { saveData?: boolean; effectiveType?: string };
      }
    ).connection;
    const slow =
      network?.saveData ||
      network?.effectiveType?.endsWith("2g") ||
      misses >= 2;
    const response = await fetch(deviceUrl(props.id) + "/live", {
      signal: c.signal,
      cache: "no-store",
      headers: {
        Accept:
          props.stream === "fmp4" ? "video/mp4" : "application/octet-stream",
        ...(slow && props.stream !== "fmp4" ? { "X-Lab-Slow": "1" } : {}),
      },
    });
    c.signal.throwIfAborted();
    if ([401, 403, 404].includes(response.status)) {
      suspend();
      error.value =
        response.status === 404 ? "画面暂不可用" : "无法查看画面，请检查权限";
      logHealth("现场画面", "访问失败 · HTTP " + response.status);
      return;
    }
    if (!response.ok || !response.body) throw Error();
    if (props.stream === "fmp4") {
      await videoStream(video.value!, response.body, c.signal, () => {
        if (controller === c && !document.hidden) freezeVideo();
      });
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
    logHealth("现场画面", "暂时没有新画面，自动重连中");
    if (misses) error.value = "画面暂不可用";
    retry = window.setTimeout(connect, 2500 * 2 ** Math.min(3, misses++));
  }
}
function resume() {
  if (!ready.value || delayed.value) void connect();
}
function showPage(event: PageTransitionEvent) {
  if (event.persisted) resume();
}
onMounted(() => {
  document.addEventListener("visibilitychange", connect);
  window.addEventListener("online", resume);
  window.addEventListener("pagehide", suspend);
  window.addEventListener("pageshow", showPage);
  connect();
});
watch(
  [() => props.id, () => props.online, () => props.via, () => props.stream],
  ([id, , , stream], [prior, , , format]) => {
    if (id !== prior || format !== stream) suspend();
    misses = 0;
    void connect();
  },
);
onBeforeUnmount(() => {
  suspend();
  cancelAnimationFrame(animation);
  document.removeEventListener("visibilitychange", connect);
  window.removeEventListener("online", resume);
  window.removeEventListener("pagehide", suspend);
  window.removeEventListener("pageshow", showPage);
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
  <Card
    as="section"
    size="panel"
    class="camera relative overflow-hidden p-0 @container"
  >
    <div class="camera-toolbar flex-wrap pointer-events-none">
      <h3><Video />现场画面</h3>
      <span
        v-if="online && resolution"
        class="camera-meta px-1.5 py-0.5 font-semibold whitespace-nowrap"
        title="相机上报分辨率"
        >{{ resolution }}</span
      >
      <span v-if="demo">示意图</span>
      <Button
        variant="ghost"
        size="icon"
        class="icon"
        title="全屏查看"
        :disabled="!hasFrame && !demo"
        @click="enlarge"
      >
        <Expand />
      </Button>
    </div>
    <button
      ref="frame"
      class="frame"
      :class="{ demo, wide: stream === 'fmp4' }"
      :aria-label="hasFrame || demo ? '放大现场画面' : undefined"
      @click="enlarge"
      :disabled="!hasFrame && !demo"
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
      <img v-if="!demo && picture" :src="picture" alt="打印机现场" />
      <span v-if="!demo && notice && hasFrame" class="delayed" role="status">{{
        notice
      }}</span>
      <span v-else-if="!demo && notice">
        <CameraOff v-if="error || !online" />{{ notice }}
      </span>
    </button>
    <CameraViewer ref="dialog" :message="notice">
      <PrinterArt v-if="demo" :openFrame="openFrame" />
      <canvas
        v-else-if="stream === 'fmp4'"
        v-show="ready"
        ref="canvas"
        aria-label="放大现场画面"
      />
      <img v-if="!demo && picture" :src="picture" alt="放大现场画面" />
    </CameraViewer>
  </Card>
</template>
<style scoped>
.camera {
  background: #0c1421;
}
.camera-toolbar,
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
  padding: 0.92rem 1rem 1.9rem var(--inset);
  color: #fff;
  font-size: 0.76rem;
  background: linear-gradient(#050b10bd, #050b1070 55%, transparent);
  text-shadow: 0 1px 3px #0008;
}
h3 {
  font-size: 0.96rem;
  font-weight: 590;
  letter-spacing: 0;
}
.camera-meta {
  font-size: 11px;
  line-height: 1.25;
  color: #fff;
  border-radius: 6px;
  background: #ffffff21;
  box-shadow: inset 0 0 0 1px #ffffff50;
}
.camera-toolbar .icon {
  color: white;
  pointer-events: auto;
  border-radius: 50%;
  width: 2.25rem;
  height: 2.25rem;
  margin-inline-start: auto;
  background: #ffffff20;
  box-shadow: inset 0 0 0 1px #ffffff30;
  backdrop-filter: blur(16px);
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
.frame .delayed {
  position: absolute;
  bottom: 1rem;
  background: #0c1421df;
  color: white;
  border-radius: 999px;
  padding: 0.4rem 0.8rem;
  font-size: 0.8rem;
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
    padding: 0.65rem 0.92rem 1.85rem;
    gap: 0.22rem 0.45rem;
  }
  .camera-toolbar .icon {
    width: 2.35rem;
    height: 2.35rem;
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
