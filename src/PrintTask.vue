<script setup lang="ts">
import { ref, watch } from "vue";
import { ChevronDown, FileBox, Layers, ListChecks } from "lucide-vue-next";
import PrintHistory from "./PrintHistory.vue";
import JobPreview from "./JobPreview.vue";
import TaskDisclosure from "./TaskDisclosure.vue";
import {
  type Device,
  active,
  deviceMessages,
  duration,
  speed,
  jobUrl,
} from "./devices";
const props = defineProps<{ device: Device; eta: string }>();
const expanded = ref(false);
watch(
  () => props.device.jobId,
  () => (expanded.value = false),
);
</script>
<template>
  <section class="task-list">
    <h3><ListChecks />打印任务</h3>
    <p v-for="err in deviceMessages(device)" :key="err" class="error">
      {{ err }}
    </p>
    <p v-if="!device.online" class="error">
      {{ device.connection === "offline" ? "设备连接已断开" : "等待新鲜遥测" }}
    </p>
    <ul>
      <li v-if="active(device)">
        <component
          :is="device.jobId ? 'button' : 'div'"
          class="task-line"
          :aria-expanded="device.jobId ? expanded : undefined"
          :aria-controls="device.jobId ? 'job-detail' : undefined"
          @click="device.jobId && (expanded = !expanded)"
        >
          <div class="name">
            <FileBox /><span class="task-name">{{
              device.task || "暂无任务信息"
            }}</span
            ><ChevronDown class="chevron push" v-if="device.jobId" />
          </div>
          <div class="task-progress">
            <div class="row">
              <b>{{ device.progress ?? "—" }}%</b>
              <span
                class="speed-mode"
                v-if="speed(device)"
                title="打印速度模式与倍率"
                >{{ speed(device) }}</span
              >
              <span class="push layers"
                ><Layers />第 {{ device.layer ?? "—" }} /
                {{ device.layers ?? "—" }} 层</span
              >
            </div>
            <div class="track">
              <div :style="{ width: (device.progress ?? 0) + '%' }" />
            </div>
          </div>
          <div class="task-time">
            <span>剩余 {{ duration(device.minutes) }}</span>
            <b v-if="eta">预计 {{ eta }} 完成</b>
          </div>
        </component>
        <TaskDisclosure
          v-if="device.jobId"
          :key="device.jobId"
          id="job-detail"
          :open="expanded"
        >
          <JobPreview :base="jobUrl(device)" :layer="device.layer" />
        </TaskDisclosure>
      </li>
      <PrintHistory
        :device="device.id"
        :active="active(device)"
        :revision="active(device) ? undefined : device.state"
      />
    </ul>
  </section>
</template>
<style scoped>
.task-list {
  padding: 0;
  container-type: inline-size;
  scroll-margin-top: 6rem;
}
h3,
.name,
.task-time,
.layers {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}
h3 {
  padding: 1rem var(--inset);
  font-size: 1rem;
  letter-spacing: -0.012em;
}
h3 svg,
.name svg {
  color: var(--green);
  width: 1.15rem;
  height: 1.15rem;
}
.error {
  margin: 0 var(--inset) 0.85rem;
}
ul {
  margin: 0;
  padding: 0;
  list-style: none;
}
li {
  border-top: 1px solid var(--hairline);
}
.task-line {
  display: block;
  width: 100%;
  text-align: left;
  padding: 1rem var(--inset);
}
.task-line:focus-visible {
  outline-offset: -3px;
}
button.task-line:hover,
button[aria-expanded="true"] {
  background: color-mix(in srgb, var(--green) 4%, transparent);
}
.task-name {
  overflow-wrap: anywhere;
  font-size: 0.96rem;
  font-weight: 600;
  letter-spacing: -0.01em;
}
.name .chevron {
  color: var(--sub);
}
[aria-expanded="true"] .chevron {
  transform: rotate(180deg);
}
.task-progress {
  margin: 0.72rem 0 0.6rem;
}
.task-progress b {
  font-size: 1.52rem;
  line-height: 1.25;
  letter-spacing: -0.035em;
  font-weight: 630;
}
.task-progress .speed-mode {
  border-radius: 2rem;
  padding: 0.14rem 0.5rem;
  margin: 0;
}
.layers,
.task-time {
  color: var(--sub);
  font-size: 0.82rem;
}
.layers svg {
  width: 1rem;
  height: 1rem;
}
.track {
  margin-top: 0.6rem;
  height: 0.42rem;
  border-radius: 1rem;
  background: var(--hairline);
}
.track div {
  border-radius: inherit;
}
.task-time {
  justify-content: space-between;
  flex-wrap: wrap;
}
.task-time b {
  color: var(--green);
  font-weight: 580;
}
:deep(.past) {
  border-color: var(--hairline);
}
:deep(.past:last-child details),
:deep(.past:last-child summary),
li:last-child .task-line {
  border-radius: 0 0 var(--panel-radius) var(--panel-radius);
}
:deep(.past summary) {
  padding: 0.9rem var(--inset);
  gap: 0.45rem 0.65rem;
  font-size: 0.875rem;
  scroll-margin-top: 6rem;
}
:deep(.past summary svg) {
  width: 1.1rem;
  height: 1.1rem;
}
:deep(.past time),
:deep(.past .result) {
  font-size: 0.775rem;
}
@container (min-width:520px) {
  :deep(.past summary) {
    grid-template-columns: auto minmax(0, 1fr) auto auto auto;
  }
  :deep(.past summary :is(.result, time, .arrow)) {
    grid-area: auto;
  }
}
@container (max-width:360px) {
  .layers svg {
    display: none;
  }
  .task-progress .row {
    column-gap: 0.4rem;
  }
  .layers,
  .task-time {
    font-size: 0.76rem;
  }
  .task-progress b {
    font-size: 1.32rem;
  }
  :deep(.past time) {
    grid-area: 3/1/4/4;
    text-align: left;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .chevron {
    transition: transform 0.24s ease;
  }
}
</style>
