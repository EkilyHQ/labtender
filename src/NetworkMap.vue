<script setup lang="ts">
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import {
  computed,
  nextTick,
  onMounted,
  onBeforeUnmount,
  ref,
  watch,
} from "vue";
import {
  Activity,
  List,
  Workflow,
  Cpu,
  Minus,
  Plus,
  Scan,
  Search,
  ChevronRight,
  X,
} from "@lucide/vue";
import ComputeCenter from "./ComputeCenter.vue";
import NetworkIcon from "./NetworkIcon.vue";
import {
  layout,
  pair,
  available,
  type Link,
  deviceStatus,
  type MappedDevice,
  type Host,
  type Vertex,
} from "./topology";

const props = defineProps<{
  hosts: Host[];
  edges?: Link[];

  tailAccess?: "Surge" | "native";

  stale: boolean;
  manage?: boolean;
}>();
const emit = defineEmits<{
  host: [id: string];
  device: [owner: string, device: MappedDevice];
  sharing: [];
}>();
const section = ref<"map" | "health" | "compute">("map");
const computing = computed(() => props.manage && section.value === "compute");
const health = computed(() => props.manage && section.value === "health");
const mapping = computed(() => !computing.value && !health.value);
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
const full = ref(true);
const pinned = ref("");
const total = computed(
  () => graph.value.vertices.filter((v) => v.device).length,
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
  layout(
    props.hosts,
    width.value,
    height.value,
    full.value ? (props.edges ?? []) : [],
  ),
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
  return v.device?.name ?? v.host.name;
}
function caption(v: Vertex) {
  if (props.stale) return "上次读取";

  if (v.connections && v.connections.length > 1)
    return (
      v.connections.filter(available).length +
      " / " +
      v.connections.length +
      " 条连接在线"
    );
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
  pinned.value = v.id;
  if (v.device) emit("device", v.host.id, v.device);
  else emit("host", v.host.id);
}
const focusGroup = computed(() => {
  const v = graph.value.vertices.find(
    (x) => x.id === (hovered.value || pinned.value),
  );
  if (!v) return;
  const group = new Set([v.id]);
  const root = props.hosts.find((h) => h.local);
  function add(a: string, b: string) {
    group.add(a);
    group.add(b);
    group.add(pair(a, b));
  }
  for (const { host } of v.connections ?? [v]) {
    if (v.device) add(host.id, v.id);
    const route = host.path ?? (root && !host.local ? [root.id, host.id] : []);
    route.slice(1).forEach((id, i) => add(route[i], id));
  }
  if (!v.device)
    for (const w of graph.value.wires)
      if (w.from === v.id || w.to === v.id) add(w.from, w.to);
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
const pointer = ref<{ id: string; x: number; y: number }>();
function showLink(e: PointerEvent, id: string) {
  if (drag || e.pointerType === "touch") return;
  pointer.value = {
    id,
    x: Math.max(8, Math.min(innerWidth - 268, e.clientX + 14)),
    y: e.clientY > innerHeight - 110 ? e.clientY - 92 : e.clientY + 16,
  };
}
const hint = computed(() => {
  const pos = pointer.value;
  if (!pos || listing.value || !mapping.value) return;
  const wire = graph.value.wires.find((w) => w.id === pos.id);
  if (!wire) return;
  const a = graph.value.vertices.find((v) => v.id === wire.from);
  const b = graph.value.vertices.find((v) => v.id === wire.to);
  if (!a || !b) return;
  const method = b.device
    ? "设备连接"
    : wire.vpn
      ? "Tailscale"
      : wire.direct
        ? "局域网直连"
        : "连接方式未知";
  const status = props.stale ? "上次读取" : wire.down ? "未连接" : "已连接";
  return {
    ...pos,
    from: title(a),
    to: title(b),
    text: [method, wire.relay ? "中转段" : "", status]
      .filter(Boolean)
      .join(" · "),
  };
});
function start(e: PointerEvent) {
  pointer.value = undefined;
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
let resizeFrame = 0;
const resize = new ResizeObserver(([{ contentRect }]) => {
  // On narrow screens the graph itself sets the board's height. Changing
  // it during size delivery can suppress WebKit's next notification.
  cancelAnimationFrame(resizeFrame);
  if (!contentRect.width) return;
  resizeFrame = requestAnimationFrame(() => {
    width.value = contentRect.width;
    height.value = contentRect.height;
  });
});
onMounted(() => resize.observe(board.value!));
onBeforeUnmount(() => {
  resize.disconnect();
  cancelAnimationFrame(resizeFrame);
});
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
  <Card as="section" size="panel" class="topology" aria-label="网络拓扑图">
    <div class="tools px-5 py-3.5 gap-4 justify-between">
      <div class="switch segments" role="group" aria-label="显示方式">
        <Button
          variant="segment"
          size="sm"
          type="button"
          :aria-pressed="mapping && !listing"
          @click="
            section = 'map';
            listMode = false;
            query = '';
          "
        >
          <Workflow />拓扑
        </Button>
        <Button
          variant="segment"
          size="sm"
          type="button"
          :aria-pressed="mapping && listing"
          @click="
            section = 'map';
            listMode = true;
          "
        >
          <List />列表
        </Button>
        <Button
          variant="segment"
          size="sm"
          v-if="manage"
          type="button"
          :aria-pressed="health"
          @click="section = 'health'"
        >
          <Activity />运行状况
        </Button>
        <Button
          variant="segment"
          size="sm"
          v-if="manage"
          type="button"
          :aria-pressed="computing"
          @click="section = 'compute'"
        >
          <Cpu />计算中心
        </Button>
      </div>
      <div
        v-if="mapping"
        class="scope text-muted-foreground text-xs gap-1 whitespace-nowrap"
      >
        <b>{{ hosts.length }}</b> 台主机 <span /> <b>{{ total }}</b> 台设备
      </div>
      <slot v-if="mapping" />
      <button
        v-if="mapping && tailAccess && !stale"
        type="button"
        class="tail-status"
        :title="
          tailAccess === 'Surge'
            ? '已检测到 Surge 的 Tailscale 代理，连线显示实际通信路径'
            : '本机已连接 Tailscale，连线显示实际通信路径'
        "
        aria-haspopup="dialog"
        @click="emit('sharing')"
      >
        <NetworkIcon relay />{{
          tailAccess === "Surge"
            ? hosts.some(
                (h) => !h.via && h.online && h.transport === "tailscale",
              )
              ? "Surge 已连接"
              : "已检测到 Surge"
            : "Tailscale 已连接"
        }}
      </button>
      <label v-if="mapping" class="filter">
        <Search aria-hidden="true" />
        <Input
          embedded
          type="search"
          placeholder="搜索主机、设备或 IP"
          aria-label="搜索主机、设备或 IP"
          v-model="query"
          @keydown.esc.stop="query = ''"
        />
        <Button
          variant="ghost"
          size="icon"
          v-if="query"
          aria-label="清空搜索"
          @click="query = ''"
        >
          <X />
        </Button>
      </label>
    </div>
    <slot v-if="health" name="health" :compute="() => (section = 'compute')" />
    <ComputeCenter v-else-if="computing" @host="emit('host', $event)" />
    <div v-else-if="listing" class="rows">
      <div
        v-for="{ h, devices } in results"
        :key="h.id"
        class="group"
        role="group"
        :aria-label="h.name"
      >
        <button
          class="map-row group-title"
          aria-haspopup="dialog"
          @click="emit('host', h.id)"
        >
          <NetworkIcon :platform="h.platform" />
          <span class="name flex-1 min-w-0 flex-wrap wrap-anywhere"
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
            class="status gap-1.5 min-w-16"
            ><i />{{ stale ? "上次读取" : h.state }}</span
          ><ChevronRight />
        </button>
        <button
          v-for="d in devices"
          class="map-row choice"
          :key="d.id"
          aria-haspopup="dialog"
          @click="emit('device', h.id, d)"
        >
          <NetworkIcon :device="d" />
          <span class="name flex-1 min-w-0 flex-wrap wrap-anywhere"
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
            class="status gap-1.5 min-w-16"
            ><i />{{ stale ? "上次读取" : deviceStatus(d, h.online) }}</span
          ><ChevronRight />
        </button>
      </div>
      <div
        v-if="!results.length"
        class="empty px-5 py-13.5 text-center text-muted-foreground"
      >
        没有找到匹配的主机或设备
        <Button variant="link" size="inline" @click="query = ''"
          >清空搜索</Button
        >
      </div>
    </div>
    <div
      v-show="mapping && !listing"
      ref="board"
      @click.self="pinned = ''"
      class="board relative grid overflow-auto select-none"
      :class="{
        compact: graph.compact,
        movable:
          !graph.compact &&
          (graph.width * scale > width + 1 ||
            graph.height * scale > height + 1),
        vacant: !total && hosts.length === 1,
      }"
      @scroll="pointer = undefined"
      @pointerdown="start"
      @pointermove="move"
      @lostpointercapture="drag = undefined"
      @mouseleave="hovered = ''"
    >
      <div v-if="width > 0" class="frame relative shrink-0" :style="frame">
        <div
          @click.self="pinned = ''"
          class="scene absolute left-0 top-0"
          :style="scene"
        >
          <svg
            class="wires"
            :viewBox="'0 0 ' + graph.width + ' ' + graph.height"
            aria-hidden="true"
          >
            <path
              v-for="wire in graph.wires"
              :key="wire.id"
              :data-from="wire.from"
              :data-to="wire.to"
              :class="{
                vpn: wire.vpn,
                relay: wire.relay,
                direct: wire.direct,
                down: wire.down || stale,
                hot: pointer
                  ? pointer.id === wire.id
                  : focusGroup?.has(wire.id),
                faded: !pointer && focusGroup && !focusGroup.has(wire.id),
              }"
              :d="wire.path"
            />
          </svg>
          <svg
            class="absolute inset-0 size-full pointer-events-none"
            aria-hidden="true"
          >
            <path
              v-for="wire in graph.wires"
              :key="wire.id"
              :d="wire.path"
              class="link-target"
              fill="none"
              stroke="transparent"
              stroke-width="16"
              vector-effect="non-scaling-stroke"
              @pointerenter="showLink($event, wire.id)"
              @pointermove="showLink($event, wire.id)"
              @pointerleave="pointer = undefined"
            />
          </svg>
          <Teleport to="body">
            <div
              v-if="hint"
              role="tooltip"
              class="link-tip fixed pointer-events-none rounded-xl border bg-card text-card-foreground shadow-lg px-3 py-2 text-xs"
              :style="{ left: hint.x + 'px', top: hint.y + 'px' }"
            >
              <div class="flex items-center gap-2 font-semibold">
                <span class="truncate">{{ hint.from }}</span>↔<span
                  class="truncate"
                  >{{ hint.to }}</span
                >
              </div>
              <div class="mt-1 text-muted-foreground">{{ hint.text }}</div>
            </div>
          </Teleport>
          <button
            v-for="v in graph.vertices"
            :key="v.id"
            :class="[
              'point',
              'map-' + v.type,
              {
                choice: !!v.device,
                home: v.host.local && !v.device,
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
                : v.host.online && (!v.device || v.device.online)
                  ? 'ready'
                  : 'offline'
            "
            :aria-label="
              title(v) +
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
            aria-haspopup="dialog"
            @click="activate(v)"
            @mouseenter="hovered = v.id"
            @mouseleave="hovered = ''"
            @focus="hovered = v.id"
            @blur="hovered = ''"
          >
            <span
              class="unit rounded-full grid place-items-center flex-none bg-card relative"
            >
              <NetworkIcon :device="v.device" :platform="v.host.platform" />
              <span
                v-if="v.type === 'host' && v.host.tailHint && !stale"
                class="also-tail absolute grid place-items-center bg-card rounded-full"
                :title="v.host.tailHint"
              >
                <NetworkIcon relay />
              </span>
            </span>
            <span class="caption min-w-0 max-w-full grid justify-items-center">
              <span class="point-title max-w-full min-w-0 text-sm"
                ><b>{{ title(v) }}</b
                ><small v-if="v.type === 'host' && v.host.local">本机</small>
                <small v-if="v.type === 'host' && v.host.slicer" class="slicer"
                  >切片</small
                ></span
              >
              <span
                class="meta min-w-0 max-w-full text-muted-foreground whitespace-nowrap text-2xs"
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
    <div
      v-if="mapping && !listing && graph.wires.length"
      class="foot px-5 py-3.5 gap-4 justify-between min-h-14 border-t border-t-hairline"
    >
      <div class="legend text-2xs text-muted-foreground">
        <div class="flex bg-muted rounded-lg p-1" v-if="hosts.length > 1">
          <Button
            variant="segment"
            size="sm"
            :aria-pressed="full"
            @click="full = true"
            >全貌</Button
          >
          <Button
            variant="segment"
            size="sm"
            :aria-pressed="!full"
            @click="full = false"
            >本机路径</Button
          >
        </div>
        <span>设备</span><span class="direct">局域网</span
        ><span class="vpn">Tailscale</span><span class="hop">中转</span>
        <span class="down">未连接</span>
      </div>
      <div
        class="zoom text-muted-foreground text-xs"
        role="group"
        aria-label="缩放拓扑图"
        v-if="!graph.compact"
      >
        <Button
          variant="ghost"
          size="icon"
          aria-label="缩小"
          title="缩小"
          :disabled="scale <= 0.6"
          @click="zoom(-1)"
        >
          <Minus />
        </Button>
        <output>{{ Math.round(scale * 100) }}%</output>
        <Button
          variant="ghost"
          size="icon"
          aria-label="放大"
          title="放大"
          :disabled="scale >= 2"
          @click="zoom(1)"
        >
          <Plus />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          aria-label="重置视图"
          title="重置视图"
          @click="zoom(0)"
        >
          <Scan />
        </Button>
      </div>
    </div>
  </Card>
</template>
<style scoped>
.topology {
  --local-link: color-mix(in srgb, var(--accent-foreground) 53%, var(--border));
  --vpn-link: color-mix(in srgb, var(--queue-ink) 74%, var(--border));
  --offline-link: color-mix(
    in srgb,
    var(--muted-foreground) 38%,
    var(--border)
  );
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
.tools {
  flex-wrap: wrap;
  border-bottom: 1px solid var(--hairline);
}
.switch svg,
.filter svg,
.zoom svg {
  width: 16px;
  height: 16px;
}
.scope b {
  color: var(--foreground);
  font-weight: 650;
}
.scope span {
  width: 3px;
  height: 3px;
  margin: 0 5px;
  border-radius: 50%;
  background: var(--input);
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
  color: var(--muted-foreground);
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
  border: 1px solid var(--border);
  border-radius: 9px;
  color: var(--foreground);
}
.filter input::placeholder {
  color: var(--muted-foreground);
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
  background-color: color-mix(in srgb, var(--background) 30%, var(--card));
  background-image: radial-gradient(
    circle,
    color-mix(in srgb, var(--grid-dot) 62%, transparent) 0.9px,
    transparent 1px
  );
  background-size: 19px 19px;
  background-position: center;
  height: clamp(425px, calc(100svh - 300px), 740px);
  grid-template-columns: 100%;
  place-items: safe center;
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
  overflow: clip;
}
.scene {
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
.link-target {
  pointer-events: stroke;
  cursor: help;
}
.link-tip > div:last-child {
  color: #cbd5e1;
}
.link-tip {
  background: #182439;
  color: white;
  border: none;
  border-radius: 10px;
  box-shadow: 0 4px 16px #13284426;
  z-index: 100;
  max-width: min(260px, 95vw);
}
.home .unit {
  outline: 3px solid var(--accent-foreground);
  outline-offset: 3px;
}
.relay:not(.down) {
  stroke-dasharray: 10 4;
}
.legend .hop:before {
  border-top-style: dashed;
}
.foot,
.legend {
  flex-wrap: wrap;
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
.point > *,
.point.line {
  pointer-events: auto;
}
.point {
  pointer-events: none;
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
  box-shadow:
    0 0 0 1px var(--input),
    0 3px 7px #112f5810;
}
.unit :deep(svg) {
  width: 78%;
  height: 76%;
}
.unit :deep(.sensor) {
  width: 50%;
  height: 50%;
  color: var(--accent-foreground);
}
.map-host .unit {
  box-shadow:
    0 0 0 1.5px var(--local-link),
    0 0 0 6px color-mix(in srgb, var(--accent-foreground) 8%, transparent),
    0 5px 12px #16396818;
}
.also-tail {
  top: -3px;
  right: -3px;
  width: clamp(19px, calc(var(--diameter) * 0.31), 26px);
  aspect-ratio: 1;
  color: var(--queue-ink);
  box-shadow:
    0 0 0 1px color-mix(in srgb, var(--vpn-link) 48%, var(--border)),
    0 2px 4px #17275018;
}
.tail-label :deep(svg) {
  width: 15px;
  height: 15px;
  color: var(--queue-ink);
}
.point:is(:focus-visible, :hover) .unit {
  box-shadow:
    0 0 0 2px var(--accent-foreground),
    0 0 0 6px var(--accent),
    var(--elevation);
}
.point[data-tone="offline"] .unit :deep(svg),
.point[data-tone="neutral"] .unit :deep(svg) {
  filter: saturate(0.6);
  opacity: 0.82;
}
.caption {
  background: var(--card);
  border-radius: 6px;
  position: relative;
  gap: 3px;
}
.line .caption {
  justify-items: start;
}
.point-title {
  gap: 5px;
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
  padding-block: 9px;
}
.legend {
  gap: 21px;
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
  border-left: 1px solid var(--border);
  left: -6px;
}
.zoom button:enabled:hover,
.map-row:hover,
.switch button:hover,
.filter button:hover {
  background: var(--accent);
  color: var(--accent-foreground);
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
  background: var(--muted);
}
.name {
  gap: 5px 12px;
}
.name b {
  font-weight: 600;
}
.ip,
.name span,
.status,
.map-row > svg:last-child {
  color: var(--muted-foreground);
  font-size: 13px;
}
.map-row > :deep(svg:first-child) {
  width: 35px;
  height: 32px;
}
.map-row > :deep(svg.sensor) {
  padding: 6px;
  color: var(--accent-foreground);
}
.ip {
  min-width: 135px;
}
.empty button {
  color: var(--accent-foreground);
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
@container (max-width:460px) {
  .switch {
    display: flex;
    width: 100%;
  }
  .switch button {
    flex: 1;
    padding-inline: 4px;
    font-size: 12px;
  }
  .switch button svg {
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
