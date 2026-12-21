<script setup lang="ts">
import { ref, watch, onBeforeUnmount, nextTick } from "vue";
import { ImageOff, LoaderCircle } from "@lucide/vue";
import { post, thumbnail, type DatasetRow } from "./dataset";
import BedImage from "./BedImage.vue";
const props = defineProps<{ item: DatasetRow; full?: boolean }>();
const url = ref(""),
  failed = ref(false);
const emit = defineEmits<{ ready: [key: string] }>();
let controller: AbortController | undefined;
const placeholder = ref<HTMLElement>();
let observer: IntersectionObserver | undefined;
function reset() {
  controller?.abort();
  observer?.disconnect();
  if (url.value) URL.revokeObjectURL(url.value);
  failed.value = false;
  url.value = "";
}
async function schedule() {
  reset();
  const job = (controller = new AbortController());
  if (props.full || !window.IntersectionObserver) return load(job);
  await nextTick();
  if (!placeholder.value || job.signal.aborted) return;
  observer = new IntersectionObserver(
    ([entry], current) => {
      if (!entry.isIntersecting || job.signal.aborted) return;
      current.disconnect();
      void load(job);
    },
    { rootMargin: "240px" },
  );
  observer.observe(placeholder.value);
}
async function load(job: AbortController) {
  try {
    const item = props.item;
    const blob = props.full
      ? await (
          await post("image", { node: item.host.node, id: item.id }, job.signal)
        ).blob()
      : await thumbnail(item, job.signal);
    if (!job.signal.aborted) url.value = URL.createObjectURL(blob);
  } catch {
    if (!job.signal.aborted) failed.value = true;
  }
}
watch(
  [
    () => props.item.key,
    () => props.item.host.online,
    () => props.item.host.replica,
  ],
  schedule,
  {
    immediate: true,
  },
);
function reconnect() {
  if (failed.value) void schedule();
}
window.addEventListener("online", reconnect);
onBeforeUnmount(() => {
  reset();
  window.removeEventListener("online", reconnect);
});
</script>
<template>
  <span
    v-if="failed"
    class="bad w-full h-full flex items-center justify-center text-muted-foreground text-xs bg-muted"
    ><ImageOff />照片不可用</span
  >
  <span
    v-else-if="!url"
    ref="placeholder"
    class="loading w-full h-full flex items-center justify-center text-muted-foreground text-xs bg-muted"
    ><LoaderCircle class="spin" aria-label="正在读取照片"
  /></span>
  <BedImage
    v-else-if="full"
    :key="item.key"
    :src="url"
    alt="打印板照片"
    @load="emit('ready', item.key)"
    @error="failed = true"
  />
  <img
    v-else
    :src="url"
    :alt="item.printer + ' 打印板'"
    @error="failed = true"
  />
</template>
<style scoped>
img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.bad,
.loading {
  min-height: 95px;
  gap: 7px;
}
</style>
