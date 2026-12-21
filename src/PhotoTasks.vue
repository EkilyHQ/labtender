<script setup lang="ts">
import { Badge } from "@/components/ui/badge";
import { FileImage } from "@lucide/vue";
import PrintHistory from "./PrintHistory.vue";
defineProps<{
  device: string;
  deviceName: string;
  online: boolean;
  error?: boolean;
  printing: boolean;
  jobs?: { task: string; format: string; state: string }[];
}>();
const labels: Record<string, string> = {
  RUNNING: "打印中",
  QUEUED: "排队中",
  HELD: "已挂起",
  PAUSE: "已暂停",
};
</script>
<template>
  <div class="photo-tasks task-list" role="region" aria-label="打印任务">
    <p role="alert" v-if="error">暂时无法读取任务，已保留历史记录</p>
    <p v-else-if="online && printing && !jobs?.length">
      正在打印，等待任务信息
    </p>
    <ul role="list">
      <li v-for="(job, i) in jobs" :key="i" class="now task-card">
        <FileImage />
        <div>
          <b>{{ job.task || "未命名任务" }}</b>
          <div class="muted">{{ job.format || "格式未上报" }}</div>
        </div>
        <Badge
          variant="status"
          :data-tone="job.state === 'RUNNING' ? 'printing' : 'neutral'"
          class="badge push"
          ><i />{{ labels[job.state] }}</Badge
        >
      </li>
      <PrintHistory
        photo
        :device-name="deviceName"
        :device="device"
        :active="!!jobs?.length"
        :revision="JSON.stringify([online, error, jobs])"
      />
    </ul>
    <footer>时间按打印机运行时长估算，缺失时使用看板记录时间。</footer>
  </div>
</template>
<style scoped>
p {
  margin: 0 0 0.75rem;
  color: var(--muted-foreground);
}
footer {
  margin: 0.8rem 0.35rem 0;
  color: var(--muted-foreground);
  font-size: 12px;
  line-height: 1.6;
}
.now {
  padding: 1rem var(--inset, 1.25rem);
  display: flex;
  gap: 12px;
  align-items: center;
}
.now div {
  overflow-wrap: anywhere;
  min-width: 0;
}
.now svg {
  color: var(--accent-foreground);
}
.now span {
  flex: none;
}
</style>
