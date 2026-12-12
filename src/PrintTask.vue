<script setup lang="ts">
import { ref, watch } from "vue";
import { ChevronDown, FileBox, Layers } from "lucide-vue-next";
import PrintHistory from "./PrintHistory.vue";
import JobPreview from "./JobPreview.vue";
import TaskDisclosure from "./TaskDisclosure.vue";
import {
  type Device,
  active,
  deviceTone,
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
  <div class="task-list" role="region" aria-label="打印任务">
    <ul role="list">
      <li
        v-if="active(device)"
        class="task-card"
        :data-tone="deviceTone(device)"
      >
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
  </div>
</template>
<style scoped>
.name,
.task-time,
.layers {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}
.name svg {
  color: var(--accent);
  width: 1.15rem;
  height: 1.15rem;
}
.name svg:first-child {
  width: 30px;
  height: 30px;
  padding: 6px;
  border-radius: 9px;
  color: var(--tone);
  background: var(--tint);
}
.task-line {
  display: block;
  width: 100%;
  text-align: left;
  border-radius: inherit;
  padding: 1rem var(--inset);
}
.task-line:focus-visible {
  outline-offset: -3px;
}
button.task-line:hover,
button[aria-expanded="true"] {
  background: color-mix(in srgb, var(--accent) 4%, transparent);
}
.task-name {
  overflow-wrap: anywhere;
  font-size: 1rem;
  font-weight: 600;
  letter-spacing: -0.01em;
}
.name .chevron {
  width: 18px;
  height: 18px;
  color: var(--sub);
}
[aria-expanded="true"] .chevron {
  transform: rotate(180deg);
}
.task-progress {
  margin: 0.85rem 0 0.7rem;
}
.task-progress b {
  font-size: clamp(1.55rem, 5.5cqi, 2.15rem);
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
  font-size: 0.85rem;
}
.layers svg {
  width: 1rem;
  height: 1rem;
}
.track {
  margin-top: 0.6rem;
  height: 0.5rem;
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
  color: var(--accent);
  font-weight: 580;
}
[aria-expanded="true"].task-line {
  border-radius: var(--panel-radius) var(--panel-radius) 0 0;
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
}
@media (prefers-reduced-motion: no-preference) {
  .chevron {
    transition: transform 0.24s ease;
  }
}
</style>
