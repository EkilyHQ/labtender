<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { nextTick, ref } from "vue";
import { Plus } from "@lucide/vue";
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
  <Button
    size="lg"
    class="new-job ml-auto compact:px-2.5 compact:text-xs max-[365px]:[&_svg]:hidden"
    aria-haspopup="dialog"
    @click="open = true"
  >
    <Plus aria-hidden="true" />新建任务
  </Button>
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
