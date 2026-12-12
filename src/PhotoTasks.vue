<script setup lang="ts">
import { FileImage } from "lucide-vue-next";
import PrintHistory from "./PrintHistory.vue";
defineProps<{
  device: string;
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
  <section class="photo-tasks">
    <h3>打印任务</h3>
    <p role="alert" v-if="error">暂时无法读取任务，已保留历史记录</p>
    <p v-else-if="online && printing && !jobs?.length">
      正在打印，等待任务信息
    </p>
    <ul>
      <li v-for="(job, i) in jobs" :key="i" class="now">
        <FileImage />
        <div>
          <b>{{ job.task || "未命名任务" }}</b>
          <div class="muted">{{ job.format || "格式未上报" }}</div>
        </div>
        <span class="badge push"><i />{{ labels[job.state] }}</span>
      </li>
      <PrintHistory
        photo
        :device="device"
        :active="!!jobs?.length"
        :revision="JSON.stringify([online, error, jobs])"
      />
    </ul>
    <footer>时间按打印机运行时长估算，缺失时使用看板记录时间。</footer>
  </section>
</template>
<style scoped>
.photo-tasks {
  padding: 0;
  container-type: inline-size;
  overflow: hidden;
}
h3 {
  padding: 16px 20px;
}
ul {
  list-style: none;
  padding: 0;
  margin: 0;
}
p,
footer,
.now {
  padding: 14px 20px;
  border-top: 1px solid var(--line);
  margin: 0;
}
footer {
  color: var(--sub);
  font-size: 12px;
  line-height: 1.6;
}
.now {
  display: flex;
  gap: 12px;
  align-items: center;
  background: var(--pale);
}
.now div {
  overflow-wrap: anywhere;
  min-width: 0;
}
.now svg {
  color: var(--green);
}
.now span {
  flex: none;
}
</style>
