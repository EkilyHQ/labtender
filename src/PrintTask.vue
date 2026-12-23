<script setup lang="ts">
import TimelineDot from "./TimelineDot.vue";
import SliceRail from "./SliceRail.vue";

import {
  activeReader,
  taskReader,
  sliceColors,
  layerPercent,
  pauseMarks,
} from "./slicePlot";
import { layerTrack } from "./plateView";
import type { PreviewInfo } from "./fileLibrary";
import { provide, computed, nextTick, ref, watch } from "vue";
import { ChevronRight, FileBox, Layers, ScanLine } from "@lucide/vue";
import QueueList from "./QueueList.vue";
import { updatedAt } from "./studioHealth";
import PrintHistory from "./PrintHistory.vue";
import ReprintDialog from "./ReprintDialog.vue";
import CurrentTaskDialog from "./CurrentTaskDialog.vue";
import {
  jobUrl,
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
  now: number;
  showCost?: boolean;
  canReprint: boolean;
}>();
const observed = ref<{ device: string; task: string; first: number }>();
const start = computed(
  () =>
    axis.value?.start ||
    (observed.value?.device === props.device.id &&
    observed.value.task === props.device.task
      ? observed.value.first
      : undefined),
);
const viewing = ref(false);
const title = computed(() =>
  props.device.calibration ? "自动校准" : props.device.task || "暂无任务信息",
);
const emit = defineEmits<{ queue: [queue: PrintQueue]; tasks: [] }>();
const request = ref<{ record: number | null; entry?: number }>();
watch(() => props.device.id, () => {
  request.value = undefined;
  viewing.value = false;
  observed.value = undefined;
});
watch(
  () => props.canReprint,
  (allowed) => {
    if (!allowed) request.value = undefined;
  },
);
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

import { liveReel, type Reel } from "./liveReels";
type Axis = { start?: number; filaments: Reel[]; preview?: PreviewInfo };
const reader = taskReader();
provide(activeReader, reader);
const image = ref<string>();
const count = ref(0);
const axis = ref<Axis>();
const tip = ref<Reel>();
watch(
  () =>
    active(props.device) && props.device.jobId && !props.device.calibration
      ? jobUrl(props.device)
      : "",
  (url, _, cleanup) => {
    axis.value = undefined;
    image.value = undefined;
    count.value = 0;
    tip.value = undefined;
    if (!url) return;
    const c = new AbortController();
    let timer: number | undefined;
    cleanup(() => {
      c.abort();
      reader.reset();
      clearTimeout(timer);
    });
    async function load() {
      try {
        const res = await fetch(url + "/timeline", {
          signal: c.signal,
          cache: "no-store",
        });
        if (res.ok) {
          const value = await res.json();
          if (c.signal.aborted || !Array.isArray(value?.filaments)) return;
          axis.value = value;
          let preview: PreviewInfo | undefined = value.preview;
          if (!preview && value.bands) {
            const old = await fetch(url + "/info", { signal: c.signal });
            if (old.ok) preview = await old.json();
          }
          if (preview?.paths && !c.signal.aborted) {
            axis.value = { ...value, preview };
            const data = await reader.load(url, preview);
            if (c.signal.aborted) return;
            count.value = data.layers.length - 1;
            image.value = layerTrack(data, sliceColors(preview)).image;
          }
          return;
        }
        if (res.status < 500) return;
      } catch {}
      if (!c.signal.aborted) timer = window.setTimeout(load, 30000);
    }
    void load();
  },
  { immediate: true },
);
function clock(epoch: number) {
  const d = new Date(epoch * 1000);
  // Compare local calendar days even across DST and year boundaries.
  const day = (v: Date) => Date.UTC(v.getFullYear(), v.getMonth(), v.getDate());
  const delta = (day(d) - day(new Date(props.now * 1000))) / 86400000;
  const prefix =
    ["前天 ", "昨天 ", "", "明天 ", "后天 "][delta + 2] ??
    d.getMonth() + 1 + "/" + d.getDate() + " ";
  return prefix + d.toTimeString().slice(0, 5);
}

const pause = computed(() =>
  pauseEta(props.device) ? props.device.nextPause?.minutes : null,
);
const total = computed(() => count.value || props.device.layers || 0);
const position = computed(() => {
  const layer = props.device.layer;
  return layer && layer > 0 && layer <= total.value
    ? layerPercent(layer, total.value)
    : null;
});
const marks = computed(() =>
  pauseMarks(
    axis.value?.preview?.pauseLayers ??
      (props.device.nextPause ? [props.device.nextPause.layer] : []),
    total.value,
  ),
);
function paint(f?: Reel) {
  return f && /^[a-f0-9]{6}$/i.test(f.color)
    ? "#" + f.color
    : "var(--hairline)";
}
const ink = computed(
  () => image.value ?? "linear-gradient(var(--hairline),var(--hairline))",
);
const live = computed(() => {
  const rows = axis.value?.filaments ?? [];
  const tools = axis.value?.preview?.slice?.filaments;
  return new Map(
    rows.map((f) => [
      f.id,
      liveReel(
        f,
        rows,
        props.device,
        (id) => tools?.find((t) => t.id === id)?.nozzle,
      ),
    ]),
  );
});
</script>
<template>
  <div ref="list" class="task-list" role="region" aria-label="打印任务">
    <p v-if="device.queueError" class="muted" role="alert">
      暂时无法读取打印队列
    </p>
    <div v-else-if="device.printQueue?.provisional && (device.printQueue.items.length || device.printQueue.incomplete)"
      class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground px-4 py-2">
      <span>{{ device.printQueue.snapshotAt ? updatedAt(device.printQueue.snapshotAt) + ' · ' : '' }}{{
        device.printQueue.needsOrder ? '合并顺序待确认' :
        device.printQueue.incomplete ? '部分任务待更新' : '核对后可统一管理'
      }}</span>
      <button v-if="showCost" type="button" class="text-accent-foreground" @click="emit('tasks')">打开任务中心</button>
    </div>
    <QueueList
      v-if="!device.queueError && device.printQueue?.items.length"
      :key="device.printQueue.planId ?? device.id"
      :device="device"
      :queue="device.printQueue"
      :manage="canReprint && !device.printQueue.readOnly"
      :can-download="showCost"
      @queue="emit('queue', $event)"
      @review="request = { record: $event.record, entry: $event.id }"
    />
    <ul role="list" class="chronology">
      <li v-if="active(device)" class="period present"><span>现在</span></li>
      <li
        v-if="active(device)"
        class="task-card"
        :data-tone="deviceTone(device)"
      >
        <TimelineDot :stamp="start" label="开始" />
        <button
          type="button"
          class="task-line"
          aria-haspopup="dialog"
          @click="viewing = true"
        >
          <div class="name flex items-center gap-2">
            <ScanLine v-if="device.calibration" /><FileBox v-else />
            <span class="task-name wrap-anywhere font-semibold">{{
              title
            }}</span>
            <ChevronRight class="chevron push" />
          </div>
          <div class="task-progress">
            <div class="row">
              <b>{{ device.progress ?? "—" }}%</b>
              <span class="remaining whitespace-nowrap"
                >剩余
                <span class="wide">{{ duration(device.minutes) }}</span><span
                  class="compact"
                  >{{
                    duration(device.minutes)
                      .replace(" 小时 ", "时")
                      .replace(" 分钟", "分")
                  }}</span
                ></span
              >
              <span
                class="speed-mode whitespace-nowrap"
                v-if="speed(device)"
                :title="speed(device)"
                >{{
                  device.readings?.speed?.mode === "标准"
                    ? "标准"
                    : speed(device)
                }}</span
              >
              <span
                v-if="!device.calibration"
                class="push layers flex items-center gap-2 text-muted-foreground whitespace-nowrap"
                ><Layers />第 {{ device.layer ?? "—" }} /
                {{ device.layers ?? "—" }} 层</span
              >
            </div>
          </div>
          <div
            class="task-time flex items-center gap-2 text-muted-foreground justify-between tabular-nums"
          >
            <span title="以首次记录该任务的时间为准">{{
              start ? clock(start) : "—"
            }}</span>
            <b v-if="eta && device.minutes != null" title="预计完成时间">{{
              clock(now + device.minutes * 60)
            }}</b>
          </div>
          <SliceRail
            live
            :image="ink"
            :progress="position"
            :marks="marks"
            :title="image ? '按层显示切片配色和暂停点' : '打印层数'"
          />
        </button>
        <div
          class="foot flex items-center flex-wrap"
          v-if="pauseEta(device) || axis?.filaments.length"
        >
          <button
            v-if="pauseEta(device)"
            class="notice"
            aria-haspopup="dialog"
            @click="viewing = true"
          >
            <strong v-if="pause != null"
              >预计 {{ clock(now + pause * 60) }} 暂停 </strong
            >{{ pauseEta(device) }}
          </button>
          <div
            class="palette flex items-center flex-wrap ml-auto relative justify-end"
            @mouseleave="tip = undefined"
            @keydown.esc="tip = undefined"
          >
            <button
              v-for="f in axis?.filaments"
              :key="f.id"
              class="reel"
              :class="{ using: live.get(f.id)?.active }"
              :aria-label="live.get(f.id)?.label"
              @mouseenter="tip = f"
              @focus="tip = f"
              @click="tip = f"
              @blur="tip = undefined"
            >
              <i :style="{ background: paint(f) }" />
            </button>
            <span v-if="tip" role="tooltip">{{ live.get(tip.id)?.label }}</span>
          </div>
        </div>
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
        :physical="device.studioHistory ? device.studioPhysical : undefined"
        :now="now"
        @current="observed = $event"
        :device-name="device.name"
        :disconnected="
          device.connection === 'stale' || device.meshOnline === false
        "
        :show-cost="showCost"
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
.name svg {
  color: var(--accent-foreground);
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
  background: color-mix(in srgb, var(--accent-foreground) 4%, transparent);
}
.task-name {
  font-size: 1rem;
  letter-spacing: -0.01em;
}
.name .chevron {
  width: 18px;
  height: 18px;
  color: var(--muted-foreground);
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
.task-progress b,
.task-progress .remaining,
.task-progress .speed-mode {
  align-self: baseline;
}
.task-progress .speed-mode {
  border-radius: 2rem;
  padding: 0.14rem 0.5rem;
  margin: 0;
}
.layers,
.task-time {
  font-size: 0.85rem;
}
.layers svg {
  width: 1rem;
  height: 1rem;
}

.task-list > ul.chronology {
  --gap: clamp(0.75rem, 2.5cqi, 1rem);
  gap: var(--gap);
  padding-left: 28px;
}
.chronology :deep(.task-card),
.chronology :deep(.history-sync),
.chronology :deep(.period) {
  position: relative;
}
.chronology :deep(.period > span) {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  font-size: 0.81rem;
  color: var(--muted-foreground);
  font-weight: 600;
  line-height: 20px;
}
.chronology .present > span {
  color: var(--accent-foreground);
}
.chronology :deep(.period > span)::before,
.chronology :deep(.period > span)::after {
  content: "";
  height: 1px;
  background: var(--border);
  flex: 0 1 48px;
}
.chronology :deep(.task-card ~ .history-sync:has(~ .task-card))::before,
.chronology :deep(.task-card ~ .period)::before,
.chronology :deep(.task-card)::before {
  content: "";
  position: absolute;
  left: -16px;
  top: 0;
  bottom: calc(-1 * var(--gap));
  width: 2px;
  background: var(--border);
}
.chronology :deep(.task-card:not(:has(~ .task-card)))::before {
  bottom: 50%;
}
.chronology :deep(.task-card:not(.task-card ~ .task-card))::before {
  top: 50%;
}
.chronology :deep(.past) {
  --dot: var(--muted-foreground);
}
.chronology :deep(.past:has(.FINISH)) {
  --dot: #1aae92;
}
.chronology :deep(.past:has(.FAILED)) {
  --dot: #e25a64;
}
.foot {
  padding: 0 var(--inset) 0.8rem;
  gap: 5px;
}
.notice {
  font-size: 0.8rem;
  color: var(--muted-foreground);
  text-align: left;
}
.notice strong {
  color: #cf761d;
  margin-right: 0.4em;
}
.reel {
  padding: 5px 3px;
}
.reel i {
  display: block;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  box-shadow: inset 0 0 0 1px #64708855;
}
.reel.using i {
  outline: 2px solid var(--accent-foreground);
  outline-offset: 2px;
}
.reel:hover i,
.reel:focus-visible i {
  outline: 2px solid var(--accent-foreground);
  outline-offset: 1px;
}
.palette span {
  position: absolute;
  right: 0;
  bottom: 100%;
  background: #14223c;
  color: white;
  font-size: 0.8rem;
  padding: 8px 12px;
  border-radius: 9px;
  width: max-content;
  max-width: min(75cqi, 320px);
  pointer-events: none;
  z-index: 3;
}
.task-progress .row {
  flex-wrap: wrap;
  row-gap: 5px;
}
.remaining {
  color: var(--muted-foreground);
  font-size: 0.85rem;
}
.task-time {
  margin: 3px 0 0;
}
.task-time b {
  color: var(--accent-foreground);
  font-weight: 580;
}
.compact {
  display: none;
}
@container (max-width:400px) {
  .compact {
    display: inline;
  }
  .wide {
    display: none;
  }
  .task-progress b {
    font-size: 1.32rem;
  }
  .task-time {
    gap: 2px;
  }

  .task-time {
    font-size: 0.75rem;
  }
  .remaining,
  .layers {
    font-size: 0.75rem;
  }
  .task-progress .row {
    column-gap: 0.35rem;
  }
  .task-progress .speed-mode {
    font-size: 0.68rem;
    padding-inline: 0.35rem;
  }
  .layers svg {
    display: none;
  }
}
</style>
