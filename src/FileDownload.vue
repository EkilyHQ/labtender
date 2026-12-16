<script setup lang="ts">
import { ref, onBeforeUnmount } from "vue";
import { Download, LoaderCircle } from "lucide-vue-next";

const props = defineProps<{ href: string; name: string }>();
const emit = defineEmits<{ requested: [] }>();
const downloading = ref(false);
const error = ref("");
const controller = new AbortController();
onBeforeUnmount(() => controller.abort());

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
  try {
    const response = await fetch(props.href, {
      signal: controller.signal,
      cache: "no-store",
    });
    if (response.status === 404) {
      error.value = "文件已移除、过期或任务已变化，请刷新后重试";
      return;
    }
    if (
      !response.ok ||
      !response.headers
        .get("content-type")
        ?.startsWith("application/octet-stream")
    )
      throw Error();
    const header = response.headers.get("content-disposition");
    const original = header?.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
    const link = document.createElement("a");
    link.download = original ? decodeURIComponent(original) : props.name;
    const blob = await response.blob();
    if (controller.signal.aborted) return;
    link.href = URL.createObjectURL(blob);
    link.click();
    emit("requested");
    window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  } catch {
    if (!controller.signal.aborted) error.value = "下载失败，请重试";
  } finally {
    downloading.value = false;
  }
}
</script>
<template>
  <div class="download-action">
    <a
      :href="href"
      :download="name"
      :aria-busy="downloading"
      aria-label="下载原文件"
      :title="'下载原文件 · ' + name"
      @click="save"
    >
      <LoaderCircle v-if="downloading" class="spin" aria-hidden="true" />
      <Download v-else aria-hidden="true" />
      <span class="download-label">下载原文件</span>
    </a>
    <span v-if="error" role="alert">{{ error }}</span>
  </div>
</template>
<style scoped>
.download-action {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.download-action a {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  font-size: 13px;
  line-height: 1.4;
  font-weight: 600;
  color: var(--accent);
  text-decoration: none;
  padding: 7px 10px;
  border-radius: 9px;
  background: var(--accent-soft);
}
.download-action a:hover {
  background: var(--line);
}
.download-action svg {
  width: 16px;
  height: 16px;
}
[role="alert"] {
  color: var(--alert);
  font-size: 13px;
}
</style>
