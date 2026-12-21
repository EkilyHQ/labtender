<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { computed, ref, watch, onMounted, onBeforeUnmount } from "vue";
import { ChevronLeft, ChevronRight, ImageOff } from "@lucide/vue";
import FoldGroup from "./FoldGroup.vue";
import BedSamples from "./BedSamples.vue";
import { bedRequest } from "./bedRequest";
import type { Device } from "./devices";

const props = defineProps<{ devices: Device[] }>();
type Shot = { id: string; captured: number; label: string; device: string };
const printers = computed(() =>
  props.devices.filter((p) => !p.meshNode && p.kind === "3d"),
);
const names = computed(
  () => new Map(printers.value.map((p) => [p.id, p.name])),
);
const shots = ref<Shot[]>([]);
const selected = ref<Shot>();
const folded = ref(false);
const page = ref(0);
const size = 4;
const visible = computed(() =>
  shots.value.slice(page.value * size, (page.value + 1) * size),
);
const images = ref<Record<string, string>>({});
const stamp = new Intl.DateTimeFormat("zh-CN", {
  month: "numeric",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});
let request: AbortController | undefined;
async function refresh() {
  request?.abort();
  const { signal } = (request = new AbortController());
  const sets = await Promise.all(
    printers.value.map(async ({ id }) => {
      try {
        const { items } = await bedRequest(id, "list", {}, signal);
        return (items as Shot[])
          .filter((s) => s.label === "pending")
          .map(({ id: key, captured }) => ({
            id: key,
            captured,
            device: id,
            label: "pending",
          }));
      } catch {
        return [];
      }
    }),
  );
  if (signal.aborted) return;
  shots.value = sets.flat().sort((a, b) => b.captured - a.captured);
  page.value = Math.min(
    page.value,
    Math.max(0, Math.ceil(shots.value.length / size) - 1),
  );
}
watch(() => printers.value.map((p) => p.id).join(","), refresh, {
  immediate: true,
});
watch(
  [visible, folded],
  ([rows, hidden], _, cleanup) => {
    const controller = new AbortController();
    cleanup(() => controller.abort());
    if (hidden) return;
    const retained: Record<string, string> = {};
    for (const row of rows)
      if (images.value[row.id]) retained[row.id] = images.value[row.id];
    images.value = retained;
    for (const row of rows) {
      if (retained[row.id]) continue;
      bedRequest(row.device, "photo", { id: row.id }, controller.signal)
        .then(({ image }) => {
          if (!controller.signal.aborted) images.value[row.id] = image;
        })
        .catch(() => {
          if (!controller.signal.aborted) images.value[row.id] = "";
        });
    }
  },
  { immediate: true },
);
let timer: number;
onMounted(() => {
  timer = window.setInterval(() => {
    if (!document.hidden && !selected.value) void refresh();
  }, 60000);
});
onBeforeUnmount(() => {
  clearInterval(timer);
  request?.abort();
});
function close() {
  selected.value = undefined;
  void refresh();
}
</script>
<template>
  <FoldGroup
    v-if="shots.length"
    panel="overview-photos"
    name="待标注照片"
    :count="shots.length"
    unit="张"
    :collapsed="folded"
    @toggle="folded = !folded"
  >
    <div class="photos grid grid-cols-4 gap-3">
      <button
        v-for="shot in visible"
        :key="shot.id"
        aria-haspopup="dialog"
        @click="selected = shot"
      >
        <span
          ><img v-if="images[shot.id]" :src="images[shot.id]" alt="" /><ImageOff
            v-else-if="images[shot.id] === ''"
            aria-label="预览不可用"
        /></span>
        <b>{{ names.get(shot.device) }}</b>
        <small>{{ stamp.format(shot.captured * 1000) }}</small>
      </button>
    </div>
    <div
      class="pages flex items-center justify-center gap-2.5 text-muted-foreground text-xs"
      v-if="shots.length > size"
    >
      <Button
        variant="ghost"
        size="icon"
        :disabled="!page"
        aria-label="上一页照片"
        @click="page--"
      >
        <ChevronLeft />
      </Button>
      {{ page + 1 }} / {{ Math.ceil(shots.length / size) }}
      <Button
        variant="ghost"
        size="icon"
        :disabled="(page + 1) * size >= shots.length"
        aria-label="下一页照片"
        @click="page++"
      >
        <ChevronRight />
      </Button>
    </div>
  </FoldGroup>
  <BedSamples
    v-if="selected && names.has(selected.device)"
    :device="selected.device"
    :name="names.get(selected.device)!"
    :initial-id="selected.id"
    :can-capture="false"
    @close="close"
  />
</template>
<style scoped>
.photos {
  padding: 4px 3px 12px;
}
.photos button {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 16px;
  overflow: hidden;
  color: var(--foreground);
  padding: 0 0 11px;
  text-align: left;
  cursor: pointer;
}
.photos button:hover {
  border-color: var(--accent-foreground);
}
.photos span {
  display: grid;
  place-items: center;
  aspect-ratio: 16/9;
  background: var(--border);
  color: var(--muted-foreground);
}
.photos img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  min-height: 0;
  min-width: 0;
}
.photos b,
.photos small {
  display: block;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  margin: 10px 12px 0;
  font-size: 14px;
}
.photos small {
  margin-top: 4px;
  font-size: 12px;
  color: var(--muted-foreground);
}
.pages button {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  color: var(--accent-foreground);
  cursor: pointer;
}
.pages button:disabled {
  opacity: 0.35;
  cursor: default;
}
@media (max-width: 720px) {
  .photos {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
