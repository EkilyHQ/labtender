<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { ref, onMounted, onBeforeUnmount } from "vue";
import script from "occt-import-js/dist/occt-import-js.js?url";
import wasm from "occt-import-js/dist/occt-import-js.wasm?url";
import workerUrl from "./step.worker.js?url&no-inline";
const props = defineProps<{ url: string }>();
const canvas = ref<HTMLCanvasElement>();
const status = ref("正在读取 STEP…"),
  dimensions = ref("");
let viewer: ReturnType<typeof import("./stepViewer").display> | undefined;
const controller = new AbortController();
let worker: Worker | undefined, timer: number | undefined;
function stop() {
  clearTimeout(timer);
  worker?.terminate();
  controller.abort();
}
function fail() {
  status.value = "无法预览此 STEP，请下载原文件查看。";
  stop();
}
onMounted(async () => {
  timer = window.setTimeout(fail, 60000);
  try {
    const response = await fetch(props.url, { signal: controller.signal });
    if (
      !response.ok ||
      !response.headers
        .get("content-type")
        ?.startsWith("application/octet-stream")
    )
      throw Error();
    const bytes = await response.arrayBuffer();
    if (controller.signal.aborted) return;
    status.value = "正在生成三维模型…";
    worker = new Worker(workerUrl);
    worker.onerror = fail;
    worker.onmessage = async ({ data }) => {
      worker?.terminate();
      try {
        if (!data) throw Error();
        const { display } = await import("./stepViewer");
        if (controller.signal.aborted || !canvas.value) return;
        viewer = display(canvas.value, data);
        clearTimeout(timer);
        dimensions.value = viewer.dimensions;
        status.value = "";
      } catch {
        fail();
      }
    };
    worker.postMessage(
      {
        script: new URL(script, location.href).href,
        wasm: new URL(wasm, location.href).href,
        bytes,
      },
      [bytes],
    );
  } catch {
    if (!controller.signal.aborted) fail();
  }
});
onBeforeUnmount(() => {
  stop();
  viewer?.dispose();
});
</script>
<template>
  <div class="step relative mt-3 overflow-hidden text-xs">
    <canvas ref="canvas" aria-label="STEP 三维预览" />
    <div v-if="status" role="status">{{ status }}</div>
    <footer v-else>
      <span>{{ dimensions }}</span><Button
        variant="link"
        size="inline"
        @click="viewer?.reset()"
        >复位</Button
      >
    </footer>
  </div>
  <p v-if="dimensions">拖动旋转 · 滚轮或双指缩放 · 尺寸为模型包围盒估算</p>
</template>
<style scoped>
.step {
  border-radius: 16px;
  background: radial-gradient(ellipse at center, #314864, #121c30);
  color: white;
}
canvas {
  display: block;
  width: 100%;
  height: clamp(245px, 40vh, 420px);
  touch-action: none;
  cursor: grab;
}
.step div {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  padding: 20px;
}
footer {
  position: absolute;
  bottom: 12px;
  left: 12px;
  right: 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  pointer-events: none;
}
footer > * {
  padding: 6px 10px;
  background: #0a1428bc;
  border-radius: 8px;
}
button {
  pointer-events: auto;
  color: white;
}
p {
  color: var(--muted-foreground);
  font-size: 12px;
}
</style>
