<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { ChevronRight, FileBox, Layers, ScanLine } from "lucide-vue-next";
import QueueList from "./QueueList.vue";
import PrintHistory from "./PrintHistory.vue";
import ReprintDialog from "./ReprintDialog.vue";
import CurrentTaskDialog from "./CurrentTaskDialog.vue";
import {
  pauseEta,
  type Device,
  type PrintQueue,
  active,
  deviceTone,
  duration,
  speed,
} from "./devices";
const props = defineProps<{
  device: Device;
  eta: string;
  canReprint: boolean;
}>();
const viewing = ref(false);
const title = computed(() =>
  props.device.calibration ? "自动校准" : props.device.task || "暂无任务信息",
);
const emit = defineEmits<{ queue: [queue: PrintQueue] }>();
const request = ref<{ record: number | null; entry?: number }>();
const list = ref<HTMLElement>();
async function added(queue: PrintQueue) {
  emit("queue", queue);
  request.value = undefined;
  await nextTick();
  list.value?.scrollIntoView({ block: "start" });
}
// The first slice identifier can arrive after the user has opened the job.
watch(
  [
    () => props.device.jobId,
    () => active(props.device),
    () => props.device.task,
  ],
  ([id, live, task], [previous, , name]) => {
    if (!live || (previous && previous !== id) || (name && name !== task))
      viewing.value = false;
  },
);
</script>
<template>
  <div ref="list" class="task-list" role="region" aria-label="打印任务">
    <p v-if="device.queueError" class="muted" role="alert">
      暂时无法读取打印队列
    </p>
    <QueueList
      v-else-if="device.printQueue?.items.length"
      :device="device"
      :queue="device.printQueue"
      :manage="canReprint"
      @queue="emit('queue', $event)"
      @review="request = { record: $event.record, entry: $event.id }"
    />
    <ul role="list">
      <li
        v-if="active(device)"
        class="task-card"
        :data-tone="deviceTone(device)"
      >
        <button
          type="button"
          class="task-line"
          aria-haspopup="dialog"
          @click="viewing = true"
        >
          <div class="name">
            <ScanLine v-if="device.calibration" /><FileBox v-else />
            <span class="task-name">{{ title }}</span>
            <ChevronRight class="chevron push" />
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
              <span v-if="!device.calibration" class="push layers"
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
          <div v-if="pauseEta(device)" class="pause-eta">
            {{ pauseEta(device) }}
          </div>
        </button>
        <KeepAlive :key="device.jobId ?? title">
          <CurrentTaskDialog
            :manage="canReprint"
            v-if="viewing"
            :device="device"
            :eta="eta"
            @close="viewing = false"
          />
        </KeepAlive>
      </li>
      <PrintHistory
        :device-name="device.name"
        :can-reprint="canReprint"
        @reprint="request = { record: $event }"
        :device="device.id"
        :active="active(device)"
        :revision="active(device) ? undefined : device.state"
      />
    </ul>
    <ReprintDialog
      v-if="request && canReprint"
      :device="device"
      :record="request.record"
      :entry="request.entry"
      @added="added"
      @queue="emit('queue', $event)"
      @close="request = undefined"
    />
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
.task-line:hover {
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
</style>
