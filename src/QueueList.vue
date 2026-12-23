<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { computed, ref, watch } from "vue";
import {
  ArrowUp,
  ArrowDown,
  ListOrdered,
  Printer,
  X,
  GripVertical,
} from "@lucide/vue";
import {
  type Device,
  type PrintQueue,
  type QueueItem,
  active,
  duration,
} from "./devices";
import QueueTaskDialog from "./QueueTaskDialog.vue";
import { editQueue } from "./printQueue";
import { guardPending } from "./operationNotice";

const props = defineProps<{
  device: Device;
  queue: PrintQueue;
  manage: boolean;
  canDownload?: boolean;
}>();
const emit = defineEmits<{
  queue: [queue: PrintQueue];
  review: [item: QueueItem];
}>();
const busy = ref(false);
const error = ref("");
guardPending(() => (busy.value ? "queue" : undefined));
const removing = ref<number>();
const selected = ref<number>();
const position = computed(() =>
  props.queue.items.findIndex((item) => item.id === selected.value),
);
const detail = computed(() => props.queue.items[position.value]);
watch(detail, (item) => {
  if (!item) selected.value = undefined;
});
function view(item: QueueItem) {
  removing.value = undefined;
  selected.value = item.id;
}
const dragging = ref<number>();
const over = ref<number>();
const first = computed(() => props.queue.items[0]);
const total = computed(() => {
  if (props.queue.items.some((item) => !item.seconds || item.review)) return "";
  return duration(
    Math.ceil(
      props.queue.items.reduce((n, item) => n + (item.seconds ?? 0), 0) / 60,
    ),
  );
});
function endDrag() {
  dragging.value = over.value = undefined;
}
watch(
  () => props.queue.revision,
  () => {
    removing.value = undefined;
    error.value = "";
    endDrag();
  },
);
async function change(entry: number, position?: number) {
  if (!props.manage || busy.value) return;
  error.value = "";
  busy.value = true;
  try {
    emit("queue", await editQueue(props.device, { entry, position }));
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
    removing.value = undefined;
  }
}
function drag(event: DragEvent, entry: number) {
  if (!event.dataTransfer || busy.value) return;
  event.dataTransfer.setData("text/plain", String(entry));
  event.dataTransfer.effectAllowed = "move";
  dragging.value = entry;
}
function drop(position: number) {
  if (
    dragging.value != null &&
    props.queue.items[position].id !== dragging.value
  )
    change(dragging.value, position);
  endDrag();
}
</script>
<template>
  <div
    class="task-card queue-list text-muted-foreground text-2xs"
    role="region"
    aria-label="打印队列"
    :aria-busy="busy"
    :data-queue-editing="removing != null || dragging != null ? '' : undefined"
  >
    <div class="heading gap-2 min-h-12 flex-wrap">
      <ListOrdered aria-hidden="true" /><b>打印队列</b
      ><span class="count">{{ queue.items.length }}</span>
      <span v-if="total" class="total">约 {{ total }}</span>
      <Button
        variant="soft"
        size="sm"
        v-if="manage && device.online && !active(device) && !first.review"
        class="review ml-auto"
        :disabled="busy"
        @click="emit('review', first)"
        aria-haspopup="dialog"
      >
        <Printer />核对首项
      </Button>
    </div>
    <ol role="list">
      <li
        v-for="(item, i) in queue.items"
        :key="item.id"
        :class="{ target: over === item.id && dragging !== item.id }"
        @dragover.prevent="dragging != null && (over = item.id)"
        @drop.prevent="drop(i)"
      >
        <span
          v-if="manage"
          class="grip self-stretch"
          aria-hidden="true"
          :draggable="!busy"
          title="拖动排序"
          @dragstart="drag($event, item.id)"
          @dragend="endDrag"
          ><GripVertical
        /></span>
        <button
          type="button"
          class="queue-item"
          aria-haspopup="dialog"
          @click="view(item)"
        >
          <span class="number text-center">{{ i + 1 }}</span>
          <span class="name flex-1 min-w-0 gap-2.5 justify-between">
            <b :title="item.task">{{ item.task }}</b>
            <span v-if="item.review" class="alert">开印状态待核对</span>
            <span v-else>{{
              item.seconds ? duration(Math.ceil(item.seconds / 60)) : "耗时未知"
            }}</span>
          </span>
        </button>
        <div
          v-if="manage && removing === item.id"
          class="actions confirm flex-none"
        >
          <Button
            variant="secondary"
            :disabled="busy"
            @click="removing = undefined"
            >取消</Button
          >
          <Button
            variant="destructive"
            class="remove"
            :disabled="busy"
            @click="change(item.id)"
          >
            确认移除
          </Button>
        </div>
        <div v-else-if="manage" class="actions flex-none">
          <Button
            variant="ghost"
            size="icon-sm"
            :aria-label="'上移第 ' + (i + 1) + ' 项'"
            title="上移"
            :disabled="busy || i === 0"
            @click="change(item.id, i - 1)"
          >
            <ArrowUp />
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            :aria-label="'下移第 ' + (i + 1) + ' 项'"
            title="下移"
            :disabled="busy || i === queue.items.length - 1"
            @click="change(item.id, i + 1)"
          >
            <ArrowDown />
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            class="remove"
            :aria-label="'移除第 ' + (i + 1) + ' 项'"
            title="从队列移除"
            :disabled="busy"
            @click="removing = item.id"
          >
            <X />
          </Button>
        </div>
      </li>
    </ol>
    <QueueTaskDialog
      v-if="detail"
      :key="detail.id"
      :manage="canDownload ?? manage"
      :device="device"
      :detail="detail"
      :position="position"
      :count="queue.items.length"
      @close="selected = undefined"
    />
    <p v-if="error" class="alert" role="alert">{{ error }}</p>
    <p v-if="queue.items.some((item) => item.review)" class="alert">
      请先核对打印机，再从队列移除待核对的任务。移除不会停止打印。
    </p>
  </div>
</template>
<style scoped>
.queue-list {
  margin-bottom: clamp(0.75rem, 2.5cqi, 1rem);
  padding: 0 var(--inset, 1.25rem);
}
.heading,
li,
.name,
.actions,
button,
.grip {
  display: flex;
  align-items: center;
}
.heading {
  padding-block: 7px;
}
.heading svg,
.number,
.count {
  color: var(--queue-ink);
}
.heading b {
  font-size: 14px;
  color: var(--foreground);
}
.count {
  background: var(--queue-soft);
  border-radius: 7px;
  font-weight: 650;
  padding: 1px 7px;
}
button {
  justify-content: center;
  min-width: 32px;
  min-height: 32px;
  border-radius: 9px;
}
button svg {
  width: 16px;
  height: 16px;
}
.queue-item:enabled:hover {
  background: var(--background);
  color: var(--accent-foreground);
}
button:disabled {
  opacity: 0.28;
}
.review svg {
  color: inherit;
}
ol {
  margin: 0;
  padding: 0;
  list-style: none;
  max-height: clamp(154px, 32vh, 340px);
  overflow-y: auto;
}
li {
  min-height: 44px;
  gap: 8px;
  padding: 5px 0;
  border-top: 1px solid var(--hairline);
}
.target {
  box-shadow: inset 0 2px var(--accent-foreground);
  background: var(--accent);
}
.grip {
  cursor: grab;
}
.grip svg {
  pointer-events: none;
  width: 15px;
  opacity: 0.7;
}
.number {
  min-width: 1.5em;
  font-weight: 650;
}
.queue-item {
  flex: 1;
  align-self: stretch;
  min-width: 0;
  gap: 8px;
  padding-right: 5px;
}
.queue-item:focus-visible {
  outline-offset: -2px;
}
.queue-item:is(:hover, :focus-visible) b {
  color: var(--accent-foreground);
}
.name b {
  font-size: 13px;
  color: var(--foreground);
  font-weight: 550;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 100%;
}
.name span {
  flex: none;
}
.confirm button {
  padding-inline: 5px;
}
.remove:enabled:hover,
.confirm .remove {
  background: var(--destructive-soft);
  color: var(--destructive);
}
.alert {
  color: var(--warning);
}
p {
  margin: 0;
  padding: 6px 0 12px;
}
@container (max-width:450px) {
  .queue-list {
    padding-inline: 12px;
  }
  .heading {
    gap: 5px;
  }
  .name {
    flex-direction: column;
    align-items: flex-start;
    gap: 0;
  }
  .grip {
    display: none;
  }
  li {
    min-height: 52px;
    gap: 5px;
  }
  button {
    min-width: 34px;
    min-height: 36px;
  }
  .review {
    padding-inline: 7px;
  }
  .review svg {
    display: none;
  }
}
@container (max-width:355px) {
  .heading:has(.review) .total {
    display: none;
  }
}
</style>
