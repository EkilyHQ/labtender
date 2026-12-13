<script setup lang="ts">
import { nextTick, ref } from "vue";
import { Plus } from "lucide-vue-next";
import type { Device, PrintQueue } from "./devices";
import ReprintDialog from "./ReprintDialog.vue";
import PhotoJobDialog from "./PhotoJobDialog.vue";

defineProps<{ device: Device }>();
const emit = defineEmits<{ queue: [queue: PrintQueue] }>();
const open = ref(false);
async function added(queue: PrintQueue) {
  emit("queue", queue);
  open.value = false;
  await nextTick();
  document
    .querySelector(".printer-page .task-list")
    ?.scrollIntoView({ block: "start" });
}
</script>
<template>
  <button class="new-job" aria-haspopup="dialog" @click="open = true">
    <Plus aria-hidden="true" />新建任务
  </button>
  <Teleport v-if="open" to=".shell">
    <PhotoJobDialog
      v-if="device.kind === 'photo'"
      :device="device"
      @close="open = false"
    />
    <ReprintDialog
      v-else
      :device="device"
      @added="added"
      @close="open = false"
    />
  </Teleport>
</template>
<style scoped>
.new-job {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  gap: 6px;
  margin-left: auto;
  min-height: 38px;
  padding-inline: 15px;
  border-radius: 12px;
  background: var(--button);
  color: var(--button-ink);
  font-weight: 600;
  white-space: nowrap;
}
.new-job:hover {
  background: var(--button-hover);
}
.new-job svg {
  width: 17px;
  height: 17px;
  stroke-width: 2.2;
}
@media (max-width: 740px) {
  .new-job {
    gap: 3px;
    font-size: 13px;
    min-height: 40px;
    padding-inline: 10px;
  }
}
@media (max-width: 365px) {
  .new-job svg {
    display: none;
  }
}
</style>
