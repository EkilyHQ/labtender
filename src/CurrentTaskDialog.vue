<script setup lang="ts">
import { computed } from "vue";
import { ScanLine } from "lucide-vue-next";
import {
  pauseEta,
  type Device,
  deviceTone,
  deviceMessages,
  duration,
  speed,
  status,
  jobUrl,
} from "./devices";
import { jobDownload } from "./taskDetails";
import TaskDialog from "./TaskDialog.vue";
import JobPreview from "./JobPreview.vue";
const props = defineProps<{ device: Device; eta: string; manage: boolean }>();
defineEmits<{ close: [] }>();
const title = computed(() =>
  props.device.calibration ? "自动校准" : props.device.task || "暂无任务信息",
);
const facts = computed<[string, string][]>(() => {
  const d = props.device;
  const items: [string, string][] = [];
  if (!d.calibration)
    items.push([
      "当前层数",
      (d.layer ?? "—") + " / " + (d.layers ?? "—") + " 层",
    ]);
  items.push(["剩余时间", duration(d.minutes)]);
  if (props.eta) items.push(["预计完成", props.eta]);
  if (speed(d)) items.push(["打印速度", speed(d)]);
  return items;
});
</script>
<template>
  <TaskDialog
    kind="当前任务"
    :title="title"
    :device="device.name"
    :state="
      status(device) +
      (device.progress == null ? '' : ' · ' + device.progress + '%')
    "
    :tone="deviceTone(device)"
    :icon="device.calibration ? ScanLine : undefined"
    :facts="facts"
    @close="$emit('close')"
  >
    <div v-if="device.progress != null" class="track detail-track">
      <div :style="{ width: device.progress + '%' }" />
    </div>
    <p class="error" v-for="message in deviceMessages(device)" :key="message">
      {{ message }}
    </p>
    <div v-if="pauseEta(device)" class="pause-eta">{{ pauseEta(device) }}</div>
    <JobPreview
      v-if="device.jobId && !device.calibration"
      :base="jobUrl(device)"
      :download="manage ? jobDownload(device.id, device.jobId) : undefined"
      :layer="device.layer"
    />
    <p v-else-if="!device.calibration" class="muted">当前任务暂无可用切片</p>
  </TaskDialog>
</template>
<style scoped>
.detail-track {
  margin-top: 1rem;
  height: 0.5rem;
  background: var(--hairline);
}
</style>
