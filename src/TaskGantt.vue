<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { scopedId, sharedCatalog, type Catalog } from "./mesh";

import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
  shallowRef,
  watch,
} from "vue";
import {
  ChartNoAxesGantt,
  ChevronLeft,
  ChevronRight,
  LocateFixed,
  RotateCw,
} from "@lucide/vue";
import TaskDialog from "./TaskDialog.vue";
import { date } from "./taskDetails";
import { active, staleDevice, status, type Device } from "./devices";
import { useTimelineScroll } from "./useTimelineScroll";
import { kindIcon } from "./templates";
import {
  intervals,
  visibleBars,
  queuePlan,
  timelineBounds,
  windowFor,
  hhmm,
  type TimelineTask,
} from "./timeline";

const props = defineProps<{
  devices: Device[];
  now: number;
  disconnected?: boolean;
}>();
const emit = defineEmits<{
  select: [device: Device];
  task: [target: Bar["target"]];
}>();
const printers = computed(() =>
  props.devices.filter((p) => p.kind === "3d" || p.kind === "photo"),
);
const hours = ref(12);
const history = shallowRef<TimelineTask[]>();
const warning = ref("");
const limited = ref(false);
let controller: AbortController | undefined;
let timer: number;
const catalogs = new Map<string, Catalog>();
const staleDevices = shallowRef(new Set<string>());
async function refresh(force: unknown = false) {
  controller?.abort();
  if (!printers.value.length || document.hidden) return;
  const request = (controller = new AbortController());
  const peers = new Map(
    printers.value
      .filter((d) => (!d.studioPhysical || d.studioHistory === false) && d.meshNode && (d.meshOnline || d.meshQuality))
      .map((d) => [d.meshNode!, { nodeId: d.meshNode!, name: d.name, offline: d.meshOnline === false }]),
  );
  try {
    await sharedCatalog(
      [...peers.values()],
      "print-timeline?days=7",
      request.signal,
      catalogs,
      (parts, localFailure) => {
        const merged: TimelineTask[] = [],
          stale = new Set<string>();
        let issue = localFailure && !parts.length ? "暂时无法加载任务记录" : "";
        const covered = new Set<string>(parts.find((p) => !p.node)?.data.covered ?? []);
        for (const { node, data, snapshot } of parts) {
          try {
            for (const row of data.items as TimelineTask[]) {
              if (snapshot && row.open) continue;
              const route = node ? scopedId(node.nodeId, row.device) : row.device;
              const owner = printers.value.find((d) => d.id === route);
              if (node && owner?.studioPhysical && covered.has(owner.studioPhysical)) continue;
              const device = !node && row.physical
                ? printers.value.find((d) => d.studioPhysical === row.physical)?.id
                : route;
              if (!device) continue;
              if (snapshot) stale.add(device);
              merged.push({ ...row, device });
            }
          } catch {
            issue = "部分任务记录不完整";
          }
        }
        staleDevices.value = stale;
        history.value = merged;
        limited.value = parts.some((p) => p.data.more || p.data.partial);
        warning.value = issue;
      },
      force === true,
    );
  } catch {
    if (!request.signal.aborted)
      warning.value = history.value?.length ? "" : "暂时无法加载任务记录";
  }
}
// The seven-day projection is already authorized and has enough information
// to show a completed task. Never use it to open a live job or a queue.
const summary = ref<{ device: string; id: number; first: number; label: string }>();
const summaryRow = computed(() => {
  const key = summary.value;
  if (!key) return;
  const row = history.value?.find(r => r.device === key.device && r.id === key.id && r.first === key.first && !r.open);
  const device = printers.value.find(d => d.id === key.device);
  if (!row || !device) return;
  const facts: [string,string][] = [
    ["首次记录",date(row.first)],
    [row.ended ? "结束时间" : "最近记录",date(row.ended ?? row.seen)],
  ];
  return {device:device.name, title:row.calibration ? "自动校准" : row.task || "未命名任务", facts, label:key.label};
});
watch(summaryRow, row => { if (!row) summary.value = undefined; });
function readOnly(bar: Bar) {
  return (
    !!props.disconnected ||
    (bar.target.kind === "record" && staleDevices.value.has(bar.target.device))
  );
}
// Snapshot events arrive every two seconds. Refresh only on task changes;
// clocks, progress and estimates can use the streamed data directly.
watch(
  () =>
    JSON.stringify(
      printers.value.map((p) => [
        p.id,
        p.online,
        p.meshOnline,
        p.state,
        p.task,
        p.jobId,
        p.photoJobs,
        p.jobsError,
      ]),
    ),
  refresh,
  { immediate: true },
);
const axis = ref<HTMLElement>();
const width = ref(650);
const observer = new ResizeObserver((entries) => {
  width.value = entries[0].contentRect.width;
});
watch(axis, (el, old) => {
  if (old) observer.unobserve(old);
  if (el) observer.observe(el);
});
onMounted(() => {
  document.addEventListener("visibilitychange", refresh);
  window.addEventListener("scroll", positionOpenTip);
  timer = window.setInterval(refresh, 60000);
});
onBeforeUnmount(() => {
  controller?.abort();
  clearInterval(timer);
  window.removeEventListener("scroll", positionOpenTip);
  observer.disconnect();
  document.removeEventListener("visibilitychange", refresh);
});
const plans = computed(() =>
  printers.value.map((device) => ({
    device,
    plan: queuePlan(device, props.now),
  })),
);
const earliest = computed(() =>
  Math.min(
    ...(history.value ?? []).map((r) => r.first).filter(Number.isFinite),
  ),
);
const bounds = computed(() =>
  timelineBounds(
    props.now,
    hours.value,
    Math.max(
      props.now,
      ...plans.value.map(
        ({ plan, device }) =>
          plan.at(-1)?.end ??
          (device.state === "RUNNING" && device.online && device.minutes
            ? props.now + device.minutes * 60
            : props.now),
      ),
    ),
    earliest.value,
  ),
);
const {
  scroller,
  start,
  distance,
  dragging,
  scroll,
  allowPan,
  wheel,
  endPan,
  move,
  zoom,
  down,
  dragMove,
  finish,
  wasDrag,
} = useTimelineScroll(bounds, width, dismiss);
const range = computed(() => windowFor(props.now, bounds.value, start.value));
const browsing = computed(() => start.value !== bounds.value.home);
const tracks = computed(() =>
  plans.value.map(({ device, plan }) => {
    const bars = intervals(history.value ?? [], device, props.now, plan);
    const count = device.printQueue?.items.length ?? 0;
    const shown = plan.filter(
      (item) => item.start < bounds.value.home + bounds.value.span,
    ).length;
    return {
      device,
      bars,
      extra: plan.length - shown,
      pending: count - plan.length,
    };
  }),
);
const rows = computed(() =>
  tracks.value.map(({ device, bars, extra, pending }) => {
    // Reserve the same row height when a queue scrolls out of view.
    const hint = device.queueError
      ? "队列暂不可用"
      : [
          extra > 0 &&
            (browsing.value
              ? "共 " + device.printQueue!.items.length + " 项排队"
              : "另有 " + extra + " 项排队"),
          pending > 0 && pending + " 项时间待定",
        ]
          .filter(Boolean)
          .join(" · ");
    return { device, hint, bars: visibleBars(bars, range.value) };
  }),
);
const labels = [
  ["running", "进行中"],
  ["forecast", "预计剩余"],
  ["queued", "排队中"],
  ["done", "已完成"],
  ["paused", "已暂停"],
  ["cancel", "已取消"],
  ["failed", "失败"],
  ["unknown", "待确认"],
];
const legend = computed(() => {
  const present = new Set<string>();
  for (const row of tracks.value)
    for (const b of row.bars) {
      present.add(b.color);
      if (b.forecastFrom != null) present.add("forecast");
    }
  return labels.filter(([color]) => present.has(color));
});
function showTick(left: number, major: boolean) {
  const { marker, live } = range.value;
  if (width.value / 6 < 56 && !major) return false;
  if (!live) return true;
  const label = Math.max(18, Math.min(width.value - 18, pixels(left)));
  const clock = Math.max(24, Math.min(width.value - 24, pixels(marker)));
  return Math.abs(label - clock) > 46;
}
const pixels = (percent: number) => (percent * width.value) / 100;
const hovered = ref<string>();
const focused = ref<string>();
const selected = computed(() => hovered.value ?? focused.value);
// Short photo jobs can be closer than one touch target. Keep the times
// to scale, but show neighbours together when they are hard to select.
type Bar = ReturnType<typeof visibleBars>[number];
// Expand only into unused time. Two short neighbours split their gap.
const minBarWidth = 4;
function hitArea(bars: Bar[], index: number) {
  const bar = bars[index];
  if (pixels(bar.width) >= 24) return;
  const previous = bars[index - 1],
    next = bars[index + 1];
  const start = (b: Bar) => pixels(b.left);
  const end = (b: Bar) => start(b) + Math.max(minBarWidth, pixels(b.width));
  const extend = (gap: number, neighbour?: Bar) =>
    -Math.max(
      0,
      Math.min(12, neighbour && pixels(neighbour.width) < 24 ? gap / 2 : gap),
    ) + "px";
  return {
    "--hit-left": extend(start(bar) - (previous ? end(previous) : 0), previous),
    "--hit-right": extend((next ? start(next) : width.value) - end(bar), next),
  };
}
function details(bar: Bar, bars: Bar[]) {
  if (pixels(bar.width) >= 24) return [bar];
  const nearby = bars.filter(
    (b) =>
      b !== bar &&
      pixels(b.width) < 24 &&
      pixels(Math.abs(b.left - bar.left)) < 12,
  );
  return [bar, ...nearby];
}
// A pointer can already be inside a bar when its hit area changes.
function track(event: PointerEvent, id: string) {
  if (!dragging.value && event.pointerType !== "touch") hovered.value = id;
}
function completed(bar: Bar) {
  const target = bar.target;
  if (target.kind !== "record") return;
  return history.value?.find(r => r.device === target.device && r.id === target.record && !r.open);
}
function openTask(event: MouseEvent, bar: Bar) {
  if (wasDrag(event)) return;
  (event.currentTarget as HTMLButtonElement).focus({ preventScroll: true });
  dismiss();
  if (readOnly(bar)) {
    const row = bar.closed && completed(bar);
    if (row) summary.value = {device:row.device,id:row.id,first:row.first,label:bar.label};
    return;
  }
  emit("task", bar.target);
}
function dismiss() {
  hovered.value = focused.value = undefined;
}
// Use the top layer to keep tooltips outside the scrollport's clip.
function placeTip(tip: HTMLElement) {
  const bar = tip.previousElementSibling!.getBoundingClientRect();
  const chart = tip.closest(".chart")!.getBoundingClientRect();
  const left = bar.x + (bar.width - tip.offsetWidth) / 2;
  tip.style.left =
    Math.max(chart.x, Math.min(left, chart.right - tip.offsetWidth)) + "px";
  const above = bar.top - tip.offsetHeight - 7;
  tip.style.top = (above >= 4 ? above : bar.bottom + 7) + "px";
}
function positionOpenTip() {
  const tip = scroller.value?.querySelector<HTMLElement>(".tip");
  if (tip) placeTip(tip);
}
const vTip = {
  mounted(el: HTMLElement) {
    el.showPopover();
    placeTip(el);
  },
  updated: placeTip,
};
function note(device: Device) {
  if (!history.value) return warning.value ? "" : "加载中…";
  if (device.telemetryOnly) return status(device);
  if (staleDevice(device)) return "暂无当前任务信息";
  if (!device.online) return "离线";
  if (device.jobsError) return "任务暂不可用";
  if (browsing.value) return "此时段无任务";
  if (active(device)) return "等待任务记录";
  if (device.printQueue?.items.length || device.queueError) return "";
  return "暂无任务";
}
</script>

<template>
  <Card
    as="section"
    size="panel"
    v-if="printers.length"
    class="gantt @container mb-gutter text-2xs text-muted-foreground"
    aria-label="任务甘特图"
    @keydown.esc.stop="dismiss"
  >
    <div class="controls">
      <h3><ChartNoAxesGantt aria-hidden="true" />任务时间线</h3>
      <div class="legend min-w-0 gap-3 flex-wrap">
        <span v-for="[color, label] in legend" :key="color"
          ><span class="swatch w-2.5 h-2.5" :class="color"></span
          >{{ label }}</span
        >
      </div>
      <div class="navigate ml-auto gap-px" role="group" aria-label="移动时间线">
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="查看更早"
          title="查看更早"
          :disabled="start <= bounds.min"
          @click="move(-2)"
        >
          <ChevronLeft />
        </Button>
        <Button
          variant="ghost"
          size="sm"
          class="today"
          aria-label="回到现在"
          title="回到现在"
          :class="{ away: browsing }"
          @click="move()"
        >
          <LocateFixed /><span>现在</span>
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="查看更晚"
          title="查看更晚"
          :disabled="start >= bounds.max"
          @click="move(2)"
        >
          <ChevronRight />
        </Button>
      </div>
      <div class="ranges segments" role="group" aria-label="时间范围">
        <Button
          variant="segment"
          size="xs"
          class="h-7 gap-0 px-3"
          v-for="n in [6, 12, 24]"
          :key="n"
          :aria-pressed="hours === n"
          :aria-label="n + ' 小时'"
          @click="
            zoom(n);
            hours = n;
          "
        >
          {{ n }}<span> 小时</span>
        </Button>
      </div>
    </div>
    <div
      class="time-scroll overflow-x-auto overflow-y-hidden select-none"
      ref="scroller"
      tabindex="0"
      role="group"
      aria-label="横向滚动查看时间线，方向键移动，Home 回到现在"
      :class="{ dragging }"
      @scroll="scroll"
      @scrollend="endPan"
      @wheel="wheel"
      @touchmove.passive="allowPan"
      @pointerdown="down"
      @pointermove="dragMove"
      @pointerup="finish"
      @pointercancel="finish"
      @lostpointercapture="finish"
      @keydown.left.prevent="move(-1)"
      @keydown.right.prevent="move(1)"
      @keydown.home.prevent="move()"
    >
      <div
        class="canvas p-1"
        :style="{ width: 'calc(100% + ' + distance + 'px)' }"
      >
        <div class="chart" :style="{ '--now': range.marker + '%' }">
          <span class="dates absolute">{{ range.days }}</span>
          <div class="axis relative" ref="axis" aria-hidden="true">
            <template v-for="tick in range.ticks" :key="tick.time">
              <span
                v-if="showTick(tick.left, tick.major)"
                :style="{ '--tick': tick.left + '%' }"
                >{{ tick.label }}</span
              >
            </template>
            <b v-if="range.live">{{ hhmm(now) }}</b>
          </div>
          <div class="lanes relative">
            <div class="guides" aria-hidden="true">
              <span
                v-for="tick in range.ticks"
                :key="tick.time"
                :style="{ left: tick.left + '%' }"
              ></span>
            </div>
            <div
              v-for="{ device, bars, hint } in rows"
              :key="device.id"
              class="lane grid items-center h-9.5"
              :class="{ additional: hint }"
            >
              <button
                class="who"
                :aria-label="
                  ['查看设备 ' + device.name, hint].filter(Boolean).join('，')
                "
                :title="[device.name, hint].filter(Boolean).join(' · ')"
                @click="$emit('select', device)"
              >
                <component
                  :is="kindIcon(device.kind)"
                  aria-hidden="true"
                /><span>{{ device.name }}</span>
                <small v-if="hint">{{ hint }}</small>
              </button>
              <div class="plot relative h-6.5">
                <span
                  v-if="!bars.length"
                  class="empty absolute left-2.5 bg-card"
                  >{{ note(device) }}</span
                >
                <template v-for="(bar, i) in bars" :key="bar.id">
                  <button
                    class="bar"
                    :class="[
                      bar.color,
                      {
                        cut: bar.clippedStart,
                        beyond: bar.clippedEnd,
                        predicted: bar.forecast > 0,
                        tiny: pixels(bar.width) < 24,
                      },
                    ]"
                    :style="[
                      { left: bar.left + '%', width: bar.width + '%' },
                      hitArea(bars, i),
                    ]"
                    :aria-label="
                      [device.name, bar.title, bar.label, bar.interval].join(
                        '，',
                      )
                    "
                    @pointermove="track($event, bar.id)"
                    @pointerleave="hovered = undefined"
                    @pointercancel="hovered = undefined"
                    @focus="focused = bar.id"
                    @blur="focused = undefined"
                    aria-haspopup="dialog"
                    :aria-disabled="readOnly(bar) && !bar.closed"
                    @click="openTask($event, bar)"
                  >
                    <span
                      v-if="pixels(bar.width) < 24"
                      class="hit-area absolute"
                      aria-hidden="true"
                    ></span>
                    <span
                      class="fill absolute inset-0 @container flex items-center"
                      :style="{ right: bar.forecast + '%' }"
                    >
                      <span v-if="bar.order" class="ordinal">{{
                        bar.order
                      }}</span>
                      <span class="caption">{{
                        bar.calibration && pixels(bar.width) >= 66
                          ? bar.title
                          : bar.compact
                      }}</span>
                    </span>
                    <span
                      v-if="bar.forecast"
                      class="estimate forecast absolute right-0"
                      :style="{ width: bar.forecast + '%' }"
                    ></span>
                  </button>
                  <div
                    v-if="selected === bar.id"
                    v-tip
                    class="tip m-0 border border-border bg-card text-muted-foreground rounded-lg pointer-events-none"
                    popover="manual"
                    aria-hidden="true"
                  >
                    <template
                      v-for="(item, index) in details(bar, bars)"
                      :key="item.id"
                    >
                      <div v-if="index < 3">
                        <div
                          class="tip-heading flex items-baseline gap-2.5 justify-between"
                        >
                          <b>{{ item.title }}</b><span>{{ item.label }}</span>
                        </div>
                        {{ item.interval }}
                      </div>
                      <div v-else-if="index === 3">
                        另有 {{ details(bar, bars).length - 3 }} 条相邻任务
                      </div>
                    </template>
                  </div>
                </template>
                <template v-if="bars.length">
                  <span
                    class="edge-blur left pointer-events-none"
                    aria-hidden="true"
                  ></span>
                  <span
                    class="edge-blur right pointer-events-none"
                    aria-hidden="true"
                  ></span>
                </template>
              </div>
            </div>
            <div v-if="range.live" class="cursor" aria-hidden="true"></div>
          </div>
        </div>
      </div>
    </div>
    <div
      class="warning gap-2 mt-2 text-warning"
      role="status"
      v-if="warning || limited"
    >
      {{ warning || "仅显示最近 500 条任务" }}
      <Button
        variant="link"
        size="inline"
        v-if="warning"
        @click="refresh(true)"
      >
        <RotateCw />重试
      </Button>
    </div>
  </Card>
  <TaskDialog v-if="summaryRow" kind="历史任务" :title="summaryRow.title"
    :device="summaryRow.device" :state="summaryRow.label" tone="neutral"
    :facts="summaryRow.facts" @close="summary=undefined" />
</template>
<style scoped>
.gantt {
  padding: 16px clamp(16px, 1.55vw, 24px) 14px;
}
.controls,
.controls h3,
.legend,
.legend > span,
.navigate,
.navigate button,
.ranges,
.who,
.warning,
.warning button {
  display: flex;
  align-items: center;
}
.controls {
  gap: 18px;
  flex-wrap: wrap;
}
h3 {
  color: var(--foreground);
  gap: 8px;
  font-size: 15px;
}
h3 svg,
.warning button {
  color: var(--accent-foreground);
}
.legend {
  flex: 1 1 0;
  line-height: 1.3;
}
.legend > span {
  gap: 5px;
  white-space: nowrap;
}
.swatch {
  border-radius: 3px;
  background: var(--paint);
}
@media (prefers-reduced-motion: no-preference) {
  .navigate button {
    transition:
      background-color 160ms,
      color 160ms,
      opacity 160ms,
      transform 120ms;
  }
  .navigate button:enabled:active {
    transform: scale(0.94);
  }
}
.navigate .today {
  padding-inline: 6px;
  font-weight: 580;
}
.navigate button:enabled:hover,
.navigate .away {
  background: var(--accent);
  color: var(--accent-foreground);
}
.navigate svg {
  width: 16px;
  height: 16px;
}
.ranges button:hover,
.who:hover,
.who:hover svg {
  color: var(--accent-foreground);
}
.time-scroll {
  overscroll-behavior-x: contain;
  scrollbar-width: none;
  margin: 6px -4px -4px;
  border-radius: 7px;
  -webkit-user-select: none;
}
.time-scroll::-webkit-scrollbar {
  display: none;
}
.chart {
  position: sticky;
  left: 4px;
  width: 100cqi;
  cursor: grab;
  --name: clamp(140px, 21cqi, 204px);
  --tip: min(252px, 100cqi);
}
.dragging .chart,
.dragging .bar {
  cursor: grabbing;
}
.dragging .bar:hover {
  box-shadow: 0 0 0 1px var(--card);
}
.dates {
  line-height: 20px;
  font-size: 11.5px;
}
.axis {
  margin-left: var(--name);
  height: 27px;
  font-size: 11.5px;
}
.axis span,
.axis b {
  position: absolute;
  line-height: 20px;
  white-space: nowrap;
}
.axis span {
  left: clamp(18px, var(--tick), calc(100% - 18px));
  transform: translateX(-50%);
}
.axis b {
  left: clamp(24px, var(--now), calc(100% - 24px));
  transform: translateX(-50%);
  background: var(--primary);
  color: var(--primary-foreground);
  font-weight: 650;
  padding: 0 7px;
  border-radius: 6px;
}
.axis:has(b)::after {
  content: "";
  position: absolute;
  width: 1px;
  bottom: 0;
  left: var(--now);
  height: 7px;
  background: var(--primary);
}
.guides,
.cursor {
  position: absolute;
  inset: 0 0 0 var(--name);
  pointer-events: none;
}
.guides span {
  position: absolute;
  top: 0;
  bottom: 0;
  border-left: 1px dashed var(--border);
}
.cursor::before {
  position: absolute;
  content: "";
  left: var(--now);
  inset-block: 0;
  background: var(--primary);
  width: 1px;
}
.lane {
  grid-template-columns: var(--name) minmax(0, 1fr);
}
.lane.additional {
  height: 54px;
}
.additional .who {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  row-gap: 0;
  align-content: center;
}
.additional .who small {
  grid-column: 2;
  color: var(--queue-ink);
  font-weight: 500;
  font-size: 11px;
}
.lane + .lane {
  border-top: 1px solid var(--hairline);
}
.who {
  font-size: 13px;
  color: var(--foreground);
  font-weight: 570;
  gap: 8px;
  min-width: 0;
  padding-right: 10px;
  height: 100%;
}
.who .linked {
  min-width: 0;
  max-width: 100%;
  line-height: 1.2;
}
.who .linked span {
  display: block;
}
.who .linked span + span {
  color: var(--muted-foreground);
  font-size: 11px;
  font-weight: 470;
}
.who svg {
  width: 16px;
  height: 16px;
  color: var(--muted-foreground);
}
.who span:not(.linked),
.caption {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.empty {
  top: 50%;
  transform: translateY(-50%);
  padding-inline: 3px;
}
.bar {
  cursor: pointer;
  position: absolute;
  display: flex;
  inset-block: 0;
  border-radius: 6px;
  color: var(--text);
  min-width: v-bind("minBarWidth + 'px'");
  background: var(--paint);
  box-shadow: 0 0 0 1px var(--card);
}
.beyond::after {
  content: "";
  position: absolute;
  right: 5px;
  top: 50%;
  width: 6px;
  height: 6px;
  border: solid var(--text);
  border-width: 2px 2px 0 0;
  transform: translateY(-50%) rotate(45deg);
}
.beyond.tiny::after {
  display: none;
}
.hit-area {
  inset: -5px var(--hit-right) -5px var(--hit-left);
}
.bar > .fill,
.bar > .estimate,
.bar::after {
  pointer-events: none;
}
.bar:hover,
.bar:focus-visible {
  box-shadow:
    0 0 0 1px var(--card),
    0 0 0 3px var(--ring);
  z-index: 2;
  outline: none;
}
.cut {
  border-top-left-radius: 0;
  border-bottom-left-radius: 0;
}
/* Anchor the fade to the viewport so adjacent bars pass through it together. */
.edge-blur {
  position: absolute;
  inset-block: -3px;
  width: min(52px, 14%);
  z-index: 3;
  background: linear-gradient(
    var(--fade-direction),
    var(--card) 15%,
    transparent 90%
  );
  backdrop-filter: blur(5px);
  mask-image: linear-gradient(
    var(--fade-direction),
    black 15%,
    rgb(0 0 0 / 30%) 60%,
    transparent
  );
}
.edge-blur.left {
  left: -2px;
  --fade-direction: to right;
}
.edge-blur.right {
  right: -2px;
  --fade-direction: to left;
}
.cursor,
.bar:focus-visible {
  z-index: 4;
}
.cut .caption {
  padding-left: min(38px, 10cqi);
}
.beyond {
  border-top-right-radius: 0;
  border-bottom-right-radius: 0;
}
.caption {
  font-size: 12px;
  font-weight: 580;
  padding-inline: 8px;
}
.ordinal {
  display: none;
}
@container (min-width: 17px) and (max-width: 44px) {
  .queued:not(.beyond) .ordinal {
    display: block;
    margin: auto;
    font-size: 11px;
    font-weight: 650;
  }
}
@container (max-width:44px) {
  .caption {
    display: none;
  }
}
.estimate {
  border-radius: 0 6px 6px 0;
  inset-block: 0;
}
.running {
  --paint: var(--primary);
  --text: var(--primary-foreground);
}
.cut .estimate {
  border-top-left-radius: 0;
  border-bottom-left-radius: 0;
}
.beyond .estimate {
  border-radius: 0;
}
.forecast {
  background:
    repeating-linear-gradient(
      120deg,
      transparent 0 4px,
      color-mix(in srgb, var(--accent-foreground) 35%, transparent) 4px 6px
    ),
    var(--accent);
}
.queued {
  --paint: var(--queue-soft);
  --text: var(--queue-ink);
}
.queued::before {
  content: "";
  position: absolute;
  inset: 0;
  border: 1px dashed color-mix(in srgb, var(--queue-ink) 58%, transparent);
  border-radius: inherit;
  pointer-events: none;
}
.swatch.queued {
  position: relative;
}
.predicted.beyond::after {
  border-color: var(--accent-foreground);
}
.queued.beyond::after {
  border-color: var(--queue-ink);
}
.done {
  --paint: color-mix(in srgb, var(--success) 14%, var(--success-soft));
  --text: color-mix(in srgb, var(--success) 78%, var(--foreground));
}
.cancel,
.unknown {
  --paint: color-mix(in srgb, var(--muted-foreground) 17%, var(--border));
  --text: var(--foreground);
}
.paused {
  --paint: color-mix(in srgb, var(--warning) 12%, var(--warning-soft));
  --text: var(--warning);
}
.failed {
  --paint: color-mix(in srgb, var(--destructive) 12%, var(--destructive-soft));
  --text: var(--destructive);
}
.tip {
  position: fixed;
  inset: auto;
  width: var(--tip);
  padding: 10px 13px;
  box-shadow: 0 6px 24px #0b193524;
  z-index: 4;
}
.tip > div + div {
  margin-top: 5px;
  border-top: 1px solid var(--border);
  padding-top: 5px;
}
.tip-heading {
  margin-bottom: 3px;
}
.tip b {
  font-size: 13px;
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow: hidden;
  color: var(--foreground);
}
.tip span {
  white-space: nowrap;
}
.warning button {
  gap: 4px;
}
.warning svg {
  width: 14px;
  height: 14px;
}
@container (max-width: 810px) {
  .controls {
    gap: 8px;
  }
  .legend {
    order: 3;
    flex-basis: 100%;
    width: 100%;
    min-height: 15px;
  }
}
@container (max-width:710px) {
  .controls {
    gap: 10px;
  }
  .legend {
    gap: 8px;
    font-size: 11px;
  }
  .ranges button {
    padding-inline: 7px;
  }
  .who {
    font-size: 12px;
  }
  .additional .who {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    justify-content: center;
    gap: 0;
  }
  .lane.additional {
    height: 60px;
  }
  .who svg {
    display: none;
  }
}
@container (max-width:590px) {
  .who > span:not(.linked) {
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    white-space: normal;
    overflow-wrap: anywhere;
    line-height: 1.25;
    text-wrap: balance;
  }
  .chart {
    --name: clamp(91px, 30cqi, 135px);
  }
  .legend {
    gap: 6px 12px;
  }
  .axis {
    font-size: 11px;
  }
  .ranges button {
    padding-inline: 7px;
  }
  .caption {
    font-size: 11px;
    padding-inline: 5px;
  }
  .axis b {
    padding-inline: 5px;
  }
  .lane {
    height: 36px;
  }
}
@container (max-width: 435px) {
  .controls {
    gap: 6px;
  }
  .ranges button {
    min-width: 31px;
    padding-inline: 5px;
  }
  .ranges button span,
  .today span {
    display: none;
  }
  .ranges button::after {
    content: "h";
  }
  .navigate button {
    min-width: 28px;
  }
}
@container (max-width: 315px) {
  .legend {
    gap: 5px 8px;
  }
  .controls h3 svg {
    display: none;
  }
  .navigate button {
    min-width: 26px;
  }
  .ranges button {
    min-width: 26px;
    padding-inline: 3px;
  }
}
@container (max-width:350px) {
  .controls h3 {
    font-size: 14px;
    gap: 5px;
  }
  .controls h3 svg {
    width: 16px;
  }
  .ranges button {
    font-size: 11px;
  }
  .who {
    font-size: 11px;
    padding-right: 6px;
  }
}
</style>
