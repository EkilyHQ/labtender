<script setup lang="ts">
import { ListOrdered } from "lucide-vue-next";
import { type Device, type QueueItem, duration } from "./devices";
import { queueUrl } from "./taskDetails";
import JobPreview from "./JobPreview.vue";
import TaskDialog from "./TaskDialog.vue";
defineProps<{
  device: Device;
  detail: QueueItem;
  position: number;
  count: number;
}>();
defineEmits<{ close: [] }>();
</script>
<template>
  <TaskDialog
    kind="排队任务"
    :title="detail.task || '未命名任务'"
    :device="device.name"
    :state="detail.review ? '开印状态待核对' : '排队中'"
    :tone="detail.review ? 'offline' : 'queue'"
    :icon="ListOrdered"
    :facts="[
      ['队列位置', '第 ' + (position + 1) + ' / ' + count + ' 项'],
      [
        '预计耗时',
        detail.seconds ? duration(Math.ceil(detail.seconds / 60)) : '耗时未知',
      ],
      ['打印盘', '第 ' + detail.plate + ' 盘'],
      ['任务来源', detail.record != null ? '历史重打' : '本地上传'],
    ]"
    @close="$emit('close')"
  >
    <JobPreview queued :base="queueUrl(device.id, detail)" :layer="null" />
  </TaskDialog>
</template>
