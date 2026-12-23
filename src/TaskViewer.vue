<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { address, route } from "./mesh";

import { computed, ref, watch, onBeforeUnmount } from "vue";
import { active, type Device, type PrintQueue } from "./devices";
import { type TaskTarget, type Entry } from "./taskDetails";
import TaskDialog from "./TaskDialog.vue";
import CurrentTaskDialog from "./CurrentTaskDialog.vue";
import QueueTaskDialog from "./QueueTaskDialog.vue";
import HistoryTaskDialog from "./HistoryTaskDialog.vue";
import ReprintDialog from "./ReprintDialog.vue";

const props = defineProps<{
  target: TaskTarget;
  device?: Device;
  eta: string;
  manage: boolean;
  disconnected: boolean;
}>();
const emit = defineEmits<{
  close: [];
  queue: [device: string, queue: PrintQueue];
}>();
const target = props.target;
const queue = computed(() => props.device?.printQueue?.items ?? []);
const position = computed(() =>
  target.kind === "queue"
    ? queue.value.findIndex((item) => (!target.taskId || item.taskId === target.taskId) &&
        (item.id === target.entry || (item.sourceDevice === target.device && item.sourceEntry === target.entry)))
    : -1,
);
const entry = computed(() => queue.value[position.value]);
const record = ref<Entry>();
const error = ref("");
const review = ref(false);
const canReprint = computed(
  () => !props.disconnected && props.manage && !!props.device?.canReprint,
);
watch(canReprint, (allowed) => {
  if (!allowed) review.value = false;
});
const live = ref(target.kind === "record" && target.live === true);
let controller: AbortController | undefined;
async function load() {
  if (target.kind !== "record") return;
  controller?.abort();
  const request = (controller = new AbortController());
  error.value = "";
  try {
    const response = await fetch(
      route(target.device, "/api/v1/print-history/" + target.record),
      {
        cache: "no-store",
        signal: request.signal,
      },
    );
    if (!response.ok) throw Error();
    const row: Entry = await response.json();
    if (row.id !== target.record || row.device !== address(target.device).id)
      throw Error();
    row.device = target.device;
    if (!request.signal.aborted) record.value = row;
  } catch {
    if (!request.signal.aborted) error.value = "暂时无法读取任务详情";
  }
}
onBeforeUnmount(() => controller?.abort());
// Once this run has finished, only use its stable history ID. A later
// run can have an identical name and a different slice.
if (target.kind === "record") {
  let jobId = target.jobId;
  if (live.value) {
    watch(
      () => props.device,
      (d) => {
        if (!live.value) return;
        if (
          !d?.online ||
          !active(d) ||
          d.task?.slice(0, 256) !== target.task ||
          (jobId && d.jobId !== jobId)
        ) {
          live.value = false;
          load();
        } else jobId ??= d.jobId;
      },
      { immediate: true },
    );
  } else load();
}
function added(queue: PrintQueue) {
  emit("queue", target.device, queue);
  emit("close");
}
</script>
<template>
  <ReprintDialog
    v-if="review && canReprint && device && record"
    :record="record.id"
    :device="device"
    @queue="emit('queue', target.device, $event)"
    @added="added"
    @close="emit('close')"
  />
  <QueueTaskDialog
    :manage="manage"
    v-else-if="entry && device"
    :device="device"
    :detail="entry"
    :position="position"
    :count="queue.length"
    @close="emit('close')"
  />
  <CurrentTaskDialog
    :manage="manage"
    v-else-if="live && device"
    :key="device.jobId"
    :device="device"
    :eta="eta"
    @close="emit('close')"
  />
  <HistoryTaskDialog
    v-else-if="record"
    :r="record"
    :read-only="disconnected"
    :device-name="
      device?.meshNode
        ? device.name
        : record.printer || device?.name || target.device
    "
    :photo="!!record.format || device?.kind === 'photo'"
    :can-reprint="canReprint"
    @reprint="review = true"
    @close="emit('close')"
  />
  <TaskDialog
    v-else
    :title="target.task || '未命名任务'"
    :device="device?.name || target.device"
    kind="任务"
    :state="
      target.kind === 'queue' ? '队列已更新' : error ? '读取失败' : '加载中'
    "
    tone="neutral"
    :facts="[]"
    @close="emit('close')"
  >
    <div
      class="message text-muted-foreground text-sm"
      v-if="target.kind === 'queue'"
      role="status"
    >
      这项任务已不在当前队列中
    </div>
    <div
      class="message text-muted-foreground text-sm"
      v-else-if="error"
      role="alert"
    >
      {{ error
      }}<Button variant="link" size="inline" type="button" @click="load"
        >重试</Button
      >
    </div>
    <div class="message text-muted-foreground text-sm" v-else role="status">
      正在读取任务详情…
    </div>
  </TaskDialog>
</template>
<style scoped>
button {
  color: var(--accent-foreground);
  font-weight: 600;
  margin-left: 0.6rem;
}
</style>
