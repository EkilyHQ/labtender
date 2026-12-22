<script setup lang="ts">
import { ref, onBeforeUnmount } from "vue";
import { Download, LoaderCircle } from "@lucide/vue";
import { bytes } from "./fileLibrary";
import { readEvent, useDelayed } from "./studioHealth";

const props = defineProps<{ href: string; name: string }>();
const emit = defineEmits<{ requested: [] }>();
const downloading = ref(false);
const error = ref("");
const slow = useDelayed(() => downloading.value);
const received = ref(0);
const total = ref(0);
const status = ref(0);
const controller = new AbortController();
onBeforeUnmount(() => controller.abort());

// Only repeat a GET before receiving a body. Never restart a partial
// transfer, materialize an error response, or follow a changed task URL.
async function readOriginal(href: string, signal: AbortSignal) {
  for (let attempt = 0; ; attempt++) {
    signal.throwIfAborted();
    try {
      const response = await fetch(href, { signal, cache: "no-store" });
      if (response.ok) return response;
      status.value = response.status;
      readEvent(href, "下载失败 · HTTP " + response.status);
      if (attempt || ![502, 503, 504].includes(response.status))
        return response;
      void response.body?.cancel().catch(() => {});
    } catch (cause) {
      if (signal.aborted || attempt || !(cause instanceof TypeError))
        throw cause;
    }
    await new Promise<void>((resolve) => window.setTimeout(resolve, 450));
  }
}
// Archive links can stream directly. Volatile links must not save an expired
// upload or a changed job's JSON error as a 3MF file.
async function save(event: MouseEvent) {
  if (!props.href.includes("/manage/files/")) {
    emit("requested");
    return;
  }
  event.preventDefault();
  if (downloading.value) return;
  downloading.value = true;
  error.value = "";
  received.value = total.value = status.value = 0;
  const { href, name } = props;
  try {
    const response = await readOriginal(href, controller.signal);
    if (response.status === 401 || response.status === 403) {
      error.value = "无法下载，请检查文件访问权限";
      return;
    }
    if (response.status === 404) {
      error.value = href.includes("/manage/files/library/")
        ? "暂时没有可读取的原件，请稍后重试"
        : "文件已移除、过期或任务已变化，请刷新后重试";
      return;
    }
    if (
      !response.ok ||
      !response.body ||
      !response.headers
        .get("content-type")
        ?.startsWith("application/octet-stream")
    )
      throw Error();
    const header = response.headers.get("content-disposition");
    const original = header?.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
    const link = document.createElement("a");
    link.download = original ? decodeURIComponent(original) : name;
    // Count delivered bytes without making a second in-memory array of chunks.
    total.value = response.headers.get("content-encoding")
      ? 0
      : Number(response.headers.get("content-length")) || 0;
    const body = response.body.pipeThrough(
      new TransformStream<Uint8Array, Uint8Array>({
        transform(chunk, sink) {
          received.value += chunk.byteLength;
          sink.enqueue(chunk);
        },
      }),
    );
    const blob = await new Response(body).blob();
    if (!blob.size || (total.value && blob.size !== total.value)) throw Error();
    if (controller.signal.aborted) return;
    link.href = URL.createObjectURL(blob);
    link.click();
    emit("requested");
    window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  } catch {
    if (!controller.signal.aborted) {
      readEvent(href, "未能读取完整原件");
      error.value = "暂时无法读取完整原件，请稍后重试";
    }
  } finally {
    downloading.value = false;
  }
}
</script>
<template>
  <div class="download-action flex flex-wrap gap-1.5 items-center">
    <a
      :href="href"
      :download="name"
      :aria-busy="downloading"
      aria-label="下载原文件"
      :title="'下载原文件 · ' + name"
      @click="save"
    >
      <LoaderCircle v-if="slow" class="spin" aria-hidden="true" />
      <Download v-else aria-hidden="true" />
      <span class="download-label">{{ slow ? "正在下载" : "下载原文件" }}</span>
    </a>
    <span
      v-if="slow"
      role="status"
      class="text-xs text-muted-foreground tabular-nums"
    >
      {{
        received
          ? bytes(received) + (total ? " / " + bytes(total) : "")
          : "正在准备文件…"
      }}
    </span>
    <span v-if="error" role="alert">{{ error }}</span>
    <details v-if="error && status" class="text-xs text-muted-foreground">
      <summary class="cursor-pointer">诊断详情</summary>
      HTTP {{ status }}
    </details>
  </div>
</template>
<style scoped>
.download-action a {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  font-size: 13px;
  line-height: 1.4;
  font-weight: 600;
  color: var(--accent-foreground);
  text-decoration: none;
  padding: 7px 10px;
  border-radius: 9px;
  background: var(--accent);
}
.download-action a:hover {
  background: var(--border);
}
.download-action svg {
  width: 16px;
  height: 16px;
}
[role="alert"] {
  color: var(--warning);
  font-size: 13px;
}
</style>
