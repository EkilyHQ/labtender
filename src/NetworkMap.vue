<script setup lang="ts">
import {
  computed,
  nextTick,
  onMounted,
  onBeforeUnmount,
  ref,
  watch,
} from "vue";
import {
  List,
  Workflow,
  Cpu,
  Minus,
  Plus,
  Scan,
  Search,
  ChevronRight,
  X,
} from "lucide-vue-next";
import ComputeCenter from "./ComputeCenter.vue";
import NetworkIcon from "./NetworkIcon.vue";
import {
  layout,
  deviceStatus,
  type MappedDevice,
  type Host,
  type Vertex,
} from "./topology";

const props = defineProps<{
  hosts: Host[];
  tail: boolean;
  tailAccess?: "Surge" | "native";
  ready: boolean;
  stale: boolean;
  manage?: boolean;
}>();
const emit = defineEmits<{
  host: [id: string];
  device: [owner: string, device: MappedDevice];
  sharing: [];
}>();
const center = ref(false);
const computing = computed(() => props.manage && center.value);
const query = ref(""),
  listMode = ref(false),
  manualScale = ref<number>();
const board = ref<HTMLDivElement>(),
  width = ref(0),
  height = ref(0);
const hovered = ref("");
const scale = computed(() => {
  if (manualScale.value !== undefined) return manualScale.value;
  if (graph.value.compact || !height.value) return 1;
  return Math.max(
    0.6,
    Math.floor(
      100 *
        Math.min(
          height.value / graph.value.height,
          width.value / graph.value.width,
          1,
        ),
    ) / 100,
  );
});
const total = computed(() =>
  props.hosts.reduce(
    (n, h) => n + h.devices.filter((d) => !d.alsoLocal && !d.duplicate).length,
    0,
  ),
);
const term = computed(() => query.value.trim().toLowerCase());
const includes = (v?: string) => v?.toLowerCase().includes(term.value);
const results = computed(() =>
  props.hosts
    .map((h) => {
      const all =
        !term.value ||
        [h.name, h.location, h.address, h.hostname].some(includes);
      const devices = all
        ? h.devices
        : h.devices.filter((d) => includes(d.name) || includes(d.host));
      return { h, devices, show: all || devices.length > 0 };
    })
    .filter((r) => r.show),
);
const listing = computed(() => listMode.value || !!term.value);
const graph = computed(() =>
  layout(props.hosts, width.value, height.value, props.tail, props.ready),
);
const scene = computed(() => ({
  width: graph.value.width + "px",
  height: graph.value.height + "px",
  transform: "scale(" + scale.value + ")",
}));
const frame = computed(() => ({
  width: graph.value.width * scale.value + "px",
  height: graph.value.height * scale.value + "px",
}));
function title(v: Vertex) {
  return v.type === "relay" ? "Tailscale" : (v.device?.name ?? v.host.name);
}
function caption(v: Vertex) {
  if (props.stale) return "上次读取";
  if (v.type === "relay") return props.ready ? "已连接" : "未连接";
  if (v.device)
    return (
      deviceStatus(v.device, v.host.online) +
      (v.device.alsoLocal
        ? " · 本机也已添加"
        : v.device.duplicate
          ? " · 多端连接"
          : "")
    );
  return v.host.state;
}
function activate(v: Vertex) {
  if (v.type === "relay" && !v.host.local) emit("host", v.host.id);
  else if (v.type === "relay") emit("sharing");
  else if (v.device) emit("device", v.host.id, v.device);
  else emit("host", v.host.id);
}
const focusGroup = computed(() => {
  const v = graph.value.vertices.find((x) => x.id === hovered.value);
  if (!v) return;
  const group = new Set([v.id]);
  if (v.host.path) {
    for (const id of v.host.path) group.add(id);
    for (const w of graph.value.wires) {
      if (w.vpn && w.from === "tailscale" && group.has(w.to)) group.add(w.from);
      if (!v.device && w.from === v.id) group.add(w.to);
    }
    return group;
  }
  for (const w of graph.value.wires) {
    if (w.from === v.id || w.to === v.id) {
      group.add(w.from);
      group.add(w.to);
    }
  }
  return group;
});
function position(v: Vertex) {
  const line = graph.value.compact || v.side === "right";
  const radius = graph.value.compact
    ? v.type === "host"
      ? 26
      : 21
    : v.type === "host"
      ? 42
      : v.type === "relay"
        ? 31
        : 29;
  return {
    left: v.x - (line ? radius : v.width / 2) + "px",
    top: v.y - radius + "px",
    width: v.width + "px",
    "--diameter": radius * 2 + "px",
  };
}
function zoom(by: number) {
  const b = board.value;
  if (!b) return;
  const prev = scale.value;
  manualScale.value =
    by === 0
      ? undefined
      : Math.max(0.6, Math.min(2, Math.round(100 * (prev + by * 0.2)) / 100));
  const ratio = scale.value / prev;
  const left = (b.scrollLeft + b.clientWidth / 2) * ratio - b.clientWidth / 2;
  const top = (b.scrollTop + b.clientHeight / 2) * ratio - b.clientHeight / 2;
  nextTick(() =>
    b.scrollTo(
      by === 0 ? 0 : left,
      by === 0 ? (graph.value.height * scale.value - b.clientHeight) / 2 : top,
    ),
  );
}
let drag: { x: number; y: number; left: number; top: number } | undefined;
function start(e: PointerEvent) {
  if (
    e.pointerType !== "mouse" ||
    e.button !== 0 ||
    (e.target as Element).closest("button")
  )
    return;
  const b = board.value!;
  if (b.scrollWidth === b.clientWidth && b.scrollHeight === b.clientHeight)
    return;
  b.setPointerCapture(e.pointerId);
  drag = { x: e.clientX, y: e.clientY, left: b.scrollLeft, top: b.scrollTop };
}
function move(e: PointerEvent) {
  if (!drag || !board.value?.hasPointerCapture(e.pointerId)) return;
  board.value.scrollTo(
    drag.left + drag.x - e.clientX,
    drag.top + drag.y - e.clientY,
  );
}
const resize = new ResizeObserver(([entry]) => {
  if (!entry.contentRect.width) return;
  width.value = entry.contentRect.width;
  height.value = entry.contentRect.height;
});
onMounted(() => resize.observe(board.value!));
onBeforeUnmount(() => resize.disconnect());
watch(
  () => graph.value.compact,
  () => {
    manualScale.value = undefined;
  },
);
watch(
  () =>
    [
      graph.value.compact,
      props.hosts.map((h) => h.id + ":" + h.devices.length).join("|"),
    ].join("/"),
  () => {
    if (!graph.value.compact && manualScale.value === undefined) zoom(0);
  },
  { immediate: true, flush: "post" },
);
</script>
<template>
  <section class="topology" aria-label="网络拓扑图">
    <div class="tools">
      <div class="switch" role="group" aria-label="显示方式">
        <button
          type="button"
          :aria-pressed="!computing && !listing"
          @click="
            center = false;
            listMode = false;
            query = '';
          "
        >
          <Workflow />拓扑
        </button>
        <button
          type="button"
          :aria-pressed="!computing && listing"
          @click="
            center = false;
            listMode = true;
          "
        >
          <List />列表
        </button>
        <button
          v-if="manage"
          type="button"
          :aria-pressed="computing"
          @click="center = true"
        >
          <Cpu />计算中心
        </button>
      </div>
      <div v-if="!computing" class="scope">
        <b>{{ hosts.length }}</b> 台主机 <span /> <b>{{ total }}</b> 台设备
      </div>
      <button
        v-if="!computing && tailAccess && !stale"
        type="button"
        class="tail-status"
        :title="
          tailAccess === 'Surge'
            ? '已检测到 Surge 的 Tailscale 代理，连线显示实际通信路径'
            : '本机已连接 Tailscale，连线显示实际通信路径'
        "
        @click="emit('sharing')"
      >
        <NetworkIcon relay />{{
          tailAccess === "Surge" ? (hosts.some(h => !h.via && h.online && h.transport === "tailscale") ? "Surge 已连接" : "已检测到 Surge") : "Tailscale 已连接"
        }}
      </button>
      <label v-if="!computing" class="filter">
        <Search aria-hidden="true" />
        <input
          type="search"
          placeholder="搜索主机、设备或 IP"
          aria-label="搜索主机、设备或 IP"
          v-model="query"
          @keydown.esc.stop="query = ''"
        />
        <button v-if="query" aria-label="清空搜索" @click="query = ''">
          <X />
        </button>
      </label>
    </div>
    <ComputeCenter v-if="computing" @host="emit('host', $event)" />
    <div v-else-if="listing" class="rows">
      <div
        v-for="{ h, devices } in results"
        :key="h.id"
        class="group"
        role="group"
        :aria-label="h.name"
      >
        <button class="map-row group-title" @click="emit('host', h.id)">
          <NetworkIcon :platform="h.platform" />
          <span class="name"
            ><b>{{ h.name }}</b
            ><small v-if="h.local">本机</small
            ><small v-if="h.tailHint" class="tail-label" :title="h.tailHint"
              ><NetworkIcon relay /></small
            ><small v-if="h.slicer">切片</small
            ><span>{{ h.location }}</span></span
          >
          <span class="ip">{{ h.address }}</span>
          <span
            :data-tone="stale ? 'neutral' : h.online ? 'ready' : 'offline'"
            class="status"
            ><i />{{ stale ? "上次读取" : h.state }}</span
          ><ChevronRight />
        </button>
        <button
          v-for="d in devices"
          class="map-row choice"
          :key="d.id"
          @click="emit('device', h.id, d)"
        >
          <NetworkIcon :device="d" />
          <span class="name"
            ><b>{{ d.name }}</b></span
          >
          <span class="ip">{{ d.host }}</span>
          <span
            :data-tone="
              stale || d.enabled === false
                ? 'neutral'
                : h.online && d.online
                  ? 'ready'
                  : 'offline'
            "
            class="status"
            ><i />{{ stale ? "上次读取" : deviceStatus(d, h.online) }}</span
          ><ChevronRight />
        </button>
      </div>
      <div v-if="!results.length" class="empty">
        没有找到匹配的主机或设备 <button @click="query = ''">清空搜索</button>
      </div>
    </div>
    <div
      v-show="!computing && !listing"
      ref="board"
      class="board"
      :class="{
        compact: graph.compact,
        movable:
          !graph.compact &&
          (graph.width * scale > width + 1 ||
            graph.height * scale > height + 1),
        vacant: !total && hosts.length === 1,
      }"
      @pointerdown="start"
      @pointermove="move"
      @lostpointercapture="drag = undefined"
      @mouseleave="hovered = ''"
    >
      <div v-if="width > 0" class="frame" :style="frame">
        <div class="scene" :style="scene">
          <svg
            class="wires"
            :viewBox="'0 0 ' + graph.width + ' ' + graph.height"
            aria-hidden="true"
          >
            <path
              v-for="wire in graph.wires"
              :key="wire.to"
              :class="{
                vpn: wire.vpn,
                direct: wire.direct,
                down: wire.down || stale,
                hot:
                  focusGroup &&
                  focusGroup.has(wire.from) &&
                  focusGroup.has(wire.to),
                faded:
                  focusGroup &&
                  !(focusGroup.has(wire.from) && focusGroup.has(wire.to)),
              }"
              :d="wire.path"
            />
          </svg>
          <button
            v-for="v in graph.vertices"
            :key="v.id"
            :class="[
              'point',
              'map-' + v.type,
              {
                choice: !!v.device,
                line: graph.compact || v.side,
                faded: focusGroup && !focusGroup.has(v.id),
              },
            ]"
            :style="position(v)"
            :title="
              [
                title(v),
                v.device?.host ?? (v.type === 'host' ? v.host.location : ''),
              ]
                .filter(Boolean)
                .join(' · ')
            "
            :data-tone="
              stale || v.device?.enabled === false
                ? 'neutral'
                : v.type === 'relay'
                  ? ready
                    ? 'ready'
                    : 'offline'
                  : v.host.online && (!v.device || v.device.online)
                    ? 'ready'
                    : 'offline'
            "
            :aria-label="
              v.type === 'relay'
                ? 'Tailscale · ' + caption(v)
                : title(v) +
                  ' · ' +
                  (v.device
                    ? v.host.name
                    : v.host.local
                      ? '本机 · ' + v.host.location
                      : v.host.location) +
                  ' · ' +
                  caption(v) +
                  (v.type === 'host' && v.host.tailHint
                    ? ' · ' + v.host.tailHint
                    : '')
            "
            @click="activate(v)"
            @mouseenter="hovered = v.id"
            @mouseleave="hovered = ''"
            @focus="hovered = v.id"
            @blur="hovered = ''"
          >
            <span class="unit">
              <NetworkIcon
                :device="v.device"
                :platform="v.host.platform"
                :relay="v.type === 'relay'"
              />
              <span
                v-if="v.type === 'host' && v.host.tailHint && !stale"
                class="also-tail"
                :title="v.host.tailHint"
              >
                <NetworkIcon relay />
              </span>
            </span>
            <span class="caption">
              <span class="point-title"
                ><b>{{ title(v) }}</b
                ><small v-if="v.type === 'host' && v.host.local">本机</small>
                <small v-if="v.type === 'host' && v.host.slicer" class="slicer"
                  >切片</small
                ></span
              >
              <span class="meta"
                ><i /><span class="caption-text">{{ caption(v) }}</span
                ><span v-if="v.type === 'leaf' && v.device?.host && v.side">{{
                  v.device.host
                }}</span
                ><span v-if="v.type === 'host' && v.host.local">{{
                  v.host.location
                }}</span></span
              >
            </span>
          </button>
        </div>
      </div>
    </div>
    <div v-if="!computing && !listing && graph.wires.length" class="foot">
      <div class="legend">
        <span>局域网</span
        ><span v-if="hosts.some((h) => h.transport === 'lan')" class="direct"
          >主机直连</span
        ><span v-if="tail" class="vpn">Tailscale</span
        ><span class="down">未连接</span>
      </div>
      <div
        class="zoom"
        role="group"
        aria-label="缩放拓扑图"
        v-if="!graph.compact"
      >
        <button
          aria-label="缩小"
          title="缩小"
          :disabled="scale <= 0.6"
          @click="zoom(-1)"
        >
          <Minus />
        </button>
        <output>{{ Math.round(scale * 100) }}%</output>
        <button
          aria-label="放大"
          title="放大"
          :disabled="scale >= 2"
          @click="zoom(1)"
        >
          <Plus />
        </button>
        <button aria-label="重置视图" title="重置视图" @click="zoom(0)">
          <Scan />
        </button>
      </div>
    </div>
  </section>
</template>
<style scoped>
.topology {
  --local-link: color-mix(in srgb, var(--accent) 53%, var(--line));
  --vpn-link: color-mix(in srgb, var(--queue-ink) 74%, var(--line));
  --offline-link: color-mix(in srgb, var(--sub) 38%, var(--line));
  padding: 0;
  overflow: hidden;
  container-type: inline-size;
}
.tools,
.foot,
.switch,
.switch button,
.scope,
.filter,
.zoom,
.legend,
.legend span,
.map-row,
.name,
.point-title,
.status,
.meta,
.zoom button,
.filter button {
  display: flex;
  align-items: center;
}
.tools,
.foot {
  padding: 14px 20px;
  gap: 16px;
  justify-content: space-between;
}
.tools {
  flex-wrap: wrap;
  border-bottom: 1px solid var(--hairline);
}
.switch {
  background: var(--bg);
  border-radius: 10px;
  padding: 3px;
  gap: 2px;
}
.switch button {
  white-space: nowrap;
  border-radius: 8px;
  gap: 6px;
  color: var(--sub);
  padding: 6px 12px;
  font-weight: 550;
  font-size: 13px;
}
.switch button[aria-pressed="true"] {
  color: var(--accent);
  background: var(--card);
  box-shadow: var(--selection-shadow);
}
.switch svg,
.filter svg,
.zoom svg {
  width: 16px;
  height: 16px;
}
.scope {
  color: var(--sub);
  font-size: 13px;
  gap: 4px;
  white-space: nowrap;
}
.scope b {
  color: var(--ink);
  font-weight: 650;
}
.scope span {
  width: 3px;
  height: 3px;
  margin: 0 5px;
  border-radius: 50%;
  background: var(--field-line);
}
.tail-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--queue-ink);
  background: color-mix(in srgb, currentColor 9%, transparent);
  font-size: 12px;
  font-weight: 550;
  white-space: nowrap;
  padding: 5px 9px;
  border-radius: 14px;
}
.tail-status :deep(svg) {
  width: 16px;
  height: 16px;
}
.tail-status:hover {
  background: color-mix(in srgb, currentColor 15%, transparent);
}
.filter {
  position: relative;
  margin-left: auto;
  color: var(--sub);
  width: min(248px, 35%);
  min-width: 0;
}
.filter > svg {
  position: absolute;
  left: 12px;
}
.topology .filter input {
  width: 100%;
  height: 36px;
  font-size: 13px;
  min-width: 0;
  padding: 7px 30px 7px 36px;
  background: transparent;
  border: 1px solid var(--line);
  border-radius: 9px;
  color: var(--ink);
}
.filter input::placeholder {
  color: var(--sub);
}
.filter input::-webkit-search-cancel-button {
  appearance: none;
}
.filter button {
  position: absolute;
  right: 0;
  padding: 9px;
}
.board {
  position: relative;
  background-color: color-mix(in srgb, var(--bg) 30%, var(--card));
  background-image: radial-gradient(
    circle,
    color-mix(in srgb, var(--grid-dot) 62%, transparent) 0.9px,
    transparent 1px
  );
  background-size: 19px 19px;
  background-position: center;
  height: clamp(425px, calc(100svh - 300px), 740px);
  display: grid;
  grid-template-columns: 100%;
  place-items: safe center;
  overflow: auto;
  user-select: none;
  scrollbar-width: thin;
}
.board.vacant:not(.compact) {
  height: clamp(230px, 35svh, 320px);
}
.board.movable {
  cursor: grab;
}
.board.movable:active {
  cursor: grabbing;
}
.frame {
  position: relative;
  flex-shrink: 0;
  overflow: clip;
}
.scene {
  position: absolute;
  left: 0;
  top: 0;
  transform-origin: top left;
}
.wires {
  width: 100%;
  height: 100%;
  fill: none;
  stroke: var(--local-link);
  stroke-width: 1.7px;
  stroke-linecap: round;
  pointer-events: none;
}
.direct {
  stroke: var(--ready-ink, #0a998c);
}
.slicer {
  color: var(--ready-ink, #0a998c);
  background: color-mix(in srgb, currentColor 11%, transparent);
}
.legend .direct:before {
  border-color: var(--ready-ink, #0a998c);
}
.vpn {
  stroke: var(--vpn-link);
}
.down {
  stroke: var(--offline-link);
  stroke-dasharray: 5 6;
}
.hot {
  stroke-width: 2.7;
}
.faded {
  opacity: 0.52;
}
.point {
  position: absolute;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 9px;
  border-radius: 12px;
  cursor: pointer;
}
.point.line {
  flex-direction: row;
  text-align: left;
  gap: 13px;
}
.unit {
  width: var(--diameter);
  height: var(--diameter);
  border-radius: 50%;
  display: grid;
  place-items: center;
  flex: none;
  background: var(--card);
  box-shadow:
    0 0 0 1px var(--field-line),
    0 3px 7px #112f5810;
  position: relative;
}
.unit :deep(svg) {
  width: 78%;
  height: 76%;
}
.unit :deep(.sensor) {
  width: 50%;
  height: 50%;
  color: var(--accent);
}
.map-host .unit {
  box-shadow:
    0 0 0 1.5px var(--local-link),
    0 0 0 6px color-mix(in srgb, var(--accent) 8%, transparent),
    0 5px 12px #16396818;
}
.also-tail {
  position: absolute;
  top: -3px;
  right: -3px;
  width: clamp(19px, calc(var(--diameter) * 0.31), 26px);
  aspect-ratio: 1;
  display: grid;
  place-items: center;
  background: var(--card);
  color: var(--queue-ink);
  border-radius: 50%;
  box-shadow:
    0 0 0 1px color-mix(in srgb, var(--vpn-link) 48%, var(--line)),
    0 2px 4px #17275018;
}
.tail-label :deep(svg) {
  width: 15px;
  height: 15px;
  color: var(--queue-ink);
}
.map-relay .unit {
  color: var(--queue-ink);
  box-shadow:
    0 0 0 1px color-mix(in srgb, var(--vpn-link) 56%, var(--line)),
    0 2px 7px #1727500d;
}
.map-relay .unit :deep(svg) {
  width: 70%;
  height: 70%;
}
.point:is(:focus-visible, :hover) .unit {
  box-shadow:
    0 0 0 2px var(--accent),
    0 0 0 6px var(--accent-soft),
    var(--elevation);
}
.point[data-tone="offline"] .unit :deep(svg),
.point[data-tone="neutral"] .unit :deep(svg) {
  filter: saturate(0.6);
  opacity: 0.82;
}
.caption {
  min-width: 0;
  max-width: 100%;
  display: grid;
  justify-items: center;
  gap: 3px;
}
.line .caption {
  justify-items: start;
}
.point-title {
  gap: 5px;
  max-width: 100%;
  min-width: 0;
  font-size: 14px;
}
.point-title b {
  font-weight: 610;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.map-host .point-title {
  font-size: 16px;
}
small {
  font-size: 11px;
  padding: 1px 6px;
  flex: none;
}
.meta {
  gap: 5px;
  min-width: 0;
  max-width: 100%;
  color: var(--sub);
  white-space: nowrap;
  font-size: 12px;
}
.meta span {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
}
.meta span:not(.caption-text):before {
  content: "·";
  margin-right: 5px;
}
.meta i {
  width: 6px;
  height: 6px;
}
.foot {
  min-height: 56px;
  padding-block: 9px;
  border-top: 1px solid var(--hairline);
}
.legend {
  gap: 21px;
  font-size: 12px;
  color: var(--sub);
}
.legend span {
  gap: 7px;
  white-space: nowrap;
}
.legend span:before {
  content: "";
  width: 24px;
  border-top: 2px solid var(--local-link);
}
.legend .vpn:before {
  border-color: var(--vpn-link);
}
.legend .down:before {
  border-top: 2px dashed var(--offline-link);
}
.zoom {
  color: var(--sub);
  font-size: 13px;
}
.zoom output {
  text-align: center;
  width: 42px;
}
.zoom button {
  width: 32px;
  height: 32px;
  justify-content: center;
  border-radius: 8px;
}
.zoom button:last-child {
  margin-left: 10px;
  position: relative;
}
.zoom button:last-child:before {
  content: "";
  height: 15px;
  position: absolute;
  border-left: 1px solid var(--line);
  left: -6px;
}
.zoom button:enabled:hover,
.map-row:hover,
.switch button:hover,
.filter button:hover {
  background: var(--accent-soft);
  color: var(--accent);
}
.map-row {
  width: 100%;
  min-width: 0;
  padding: 13px 22px;
  gap: 13px;
  border-bottom: 1px solid var(--hairline);
}
.map-row.choice {
  padding-left: 51px;
}
.group-title {
  background: var(--panel);
}
.name {
  flex: 1;
  min-width: 0;
  flex-wrap: wrap;
  gap: 5px 12px;
  overflow-wrap: anywhere;
}
.name b {
  font-weight: 600;
}
.ip,
.name span,
.status,
.map-row > svg:last-child {
  color: var(--sub);
  font-size: 13px;
}
.map-row > :deep(svg:first-child) {
  width: 35px;
  height: 32px;
}
.map-row > :deep(svg.sensor) {
  padding: 6px;
  color: var(--accent);
}
.status {
  gap: 6px;
  min-width: 64px;
}
.ip {
  min-width: 135px;
}
.empty {
  padding: 54px 20px;
  text-align: center;
  color: var(--sub);
}
.empty button {
  color: var(--accent);
  margin-left: 8px;
}
@container (max-width:709px) {
  .board {
    height: auto;
    display: block;
    overflow: hidden;
    cursor: auto;
  }
  .board .point {
    gap: 9px;
  }
  .point-title,
  .map-host .point-title {
    font-size: 14px;
  }
  .point .meta {
    font-size: 12px;
  }
  .foot {
    min-height: 48px;
    padding: 10px 14px;
  }
  .legend {
    gap: 8px 13px;
    flex-wrap: wrap;
  }
  .legend span:before {
    width: 17px;
  }
  .tools {
    padding: 12px;
    gap: 10px;
    flex-wrap: wrap;
  }
  .scope {
    margin-left: auto;
    font-size: 12px;
  }
  .filter {
    width: 100%;
  }
  .tail-status {
    order: 1;
    padding-inline: 7px;
    font-size: 11px;
  }
  .tail-status + .filter {
    flex: 1 1 calc(100% - 139px);
  }
  .filter input {
    font-size: 16px;
  }
  .switch button {
    padding: 6px 9px;
  }
  .map-row,
  .map-row.choice {
    display: grid;
    grid-template-columns: 29px minmax(0, 1fr) auto 14px;
    gap: 1px 9px;
    padding: 12px;
  }
  .map-row.choice {
    padding-left: 24px;
  }
  .map-row > :deep(svg:first-child) {
    grid-area: 1/1/3/2;
    width: 28px;
  }
  .map-row > svg:last-child {
    grid-area: 1/4/3/5;
    width: 14px;
  }
  .status {
    grid-area: 1/3/3/4;
    min-width: 0;
    font-size: 12px;
  }
  .ip {
    grid-area: 2/2/3/3;
    font-size: 12px;
    min-width: 0;
  }
  .name {
    font-size: 13px;
    gap: 3px;
  }
  .name span {
    display: none;
  }
}
@container (max-width:350px) {
  .switch button {
    font-size: 12px;
    gap: 3px;
    padding: 6px;
  }
  .legend {
    gap: 9px;
    font-size: 11px;
  }
  .legend span {
    gap: 4px;
  }
  .scope span {
    margin: 0 2px;
  }
  .meta span {
    display: none;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .wires path,
  .unit {
    transition:
      opacity 0.16s,
      stroke-width 0.16s,
      box-shadow 0.16s;
  }
}
</style>
