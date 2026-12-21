<script setup lang="ts">
import { ref, watch, onBeforeUnmount } from "vue";
import { ImageOff, LoaderCircle } from "@lucide/vue";
import { post, type DatasetRow } from "./dataset";
import BedImage from "./BedImage.vue";
const props = defineProps<{ item: DatasetRow; full?: boolean }>();
const url = ref(""),
  failed = ref(false);
const emit = defineEmits<{ ready: [key: string] }>();
let controller: AbortController | undefined;
function reset() {
  controller?.abort();
  if (url.value) URL.revokeObjectURL(url.value);
  failed.value = false;
  url.value = "";
}
async function load() {
  reset();
  const job = (controller = new AbortController());
  try {
    const raw = await post(
      props.full ? "image" : "thumb",
      { node: props.item.host.node, id: props.item.id },
      job.signal,
    );
    const blob = await raw.blob();
    if (!job.signal.aborted) url.value = URL.createObjectURL(blob);
  } catch {
    if (!job.signal.aborted) failed.value = true;
  }
}
watch([() => props.item.key, () => props.item.host.online], load, {
  immediate: true,
});
onBeforeUnmount(reset);
</script>
<template>
  <span
    v-if="failed"
    class="bad w-full h-full flex items-center justify-center text-muted-foreground text-xs bg-muted"
    ><ImageOff />照片不可用</span
  >
  <span
    v-else-if="!url"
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
