<script setup lang="ts">
import SyncBadge from "./SyncBadge.vue";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Card } from "@/components/ui/card";
import { lastSnapshot, time } from "./devices";
import DeviceConnections from "./DeviceConnections.vue";
import { computed } from "vue";
import {
  ChevronLeft,
  Menu,
  Box,
  Heater,
  Thermometer,
  Spool,
} from "@lucide/vue";
import DeviceBadge from "./DeviceBadge.vue";
import NewJobButton from "./NewJobButton.vue";
import { BellRing } from "@lucide/vue";
import { enabled, blocked, toggle } from "./browserAlerts";
import PrinterSwitch from "./PrinterSwitch.vue";
import PrinterSpeed from "./PrinterSpeed.vue";
import Camera from "./Camera.vue";
import PrinterReadings from "./PrinterReadings.vue";
import PrintTask from "./PrintTask.vue";
import {
  type Device,
  type PrintQueue,
  deviceMessages,
  cameraWarning,
  deviceTone,
  status,
  temps,
  temp,
  trayText,
} from "./devices";
const props = defineProps<{
  device: Device;
  via?: string;
  demo: boolean;
  manage: boolean;
  eta: string;
  now: number;
  backLabel: string;
  disconnected?: boolean;
}>();
defineEmits<{
  back: [];
  connect: [id: string];
  queue: [device: string, queue: PrintQueue];
}>();
function nozzleSpec(device: Device, key: string) {
  if (!device.online || !["nozzle", "tool0", "tool1"].includes(key)) return "";
  const nozzle = device.readings?.nozzles.find((n) =>
    n.index === null ? key === "nozzle" : key === "tool" + n.index,
  );
  if (!nozzle) return "";
  return [
    nozzle.material,
    nozzle.diameter != null ? nozzle.diameter + " mm" : null,
  ]
    .filter(Boolean)
    .join(" ");
}
const light = computed(() =>
  props.device.panels.includes("camera")
    ? props.device.readings?.lights?.chamber_light
    : undefined,
);
const speedMode = computed(() => {
  const d = props.device;
  return d.online && d.state === "RUNNING" && !d.calibration && d.jobId
    ? d.readings?.speed?.mode
    : null;
});
const sound = computed(() => props.device.readings?.promptSound);
const sync = computed(() => {
  const d = props.device;
  if (d.meshOnline === false)
    return {
      label: "已断开",
      note: props.disconnected ? "看板正在重连" : "远程主机已断开",
    };
  if (d.meshVia)
    return {
      label: "中转连接",
      note:
        (props.via ? "经 " + props.via + " 中转" : "经工作室主机中转") +
        " · 设备和队列仍由 " + (d.meshHost || "来源主机") + " 管理",
    };
  const q = d.meshQuality;
  if (!q) return { label: "待更新", note: "等待远程主机上报" };
  return {
    label: q.slow ? "较慢" : "同步正常",
    note: [
      q.slow ? "网络较慢" : "远程同步",
      q.age + " 秒前更新",
      "最近传输约 " + q.delay + " 秒",
      "同步间隔超过 12 秒 " + q.gaps + " 次",
    ].join(" · "),
  };
});
const alternative = computed(() =>
  props.device.connections?.find((c) => c.id !== props.device.id && c.online),
);
const temperatureRows = computed(() => {
  const device = props.device;
  const order = ["tool0", "tool1", "nozzle", "bed", "chamber"];
  return temps(device)
    .map(([key, pair]) => ({ key, pair, spec: nozzleSpec(device, key) }))
    .sort((a, b) => order.indexOf(a.key) - order.indexOf(b.key));
});
</script>
<template>
  <main class="printer-page min-w-0">
    <header class="printer-head">
      <div class="head-inner flex items-center min-h-21">
        <Button
          variant="ghost"
          size="icon"
          class="icon menu"
          aria-label="设备导航"
          popovertarget="navigation"
        >
          <Menu />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          class="icon back"
          :aria-label="backLabel"
          @click="$emit('back')"
        >
          <ChevronLeft />
        </Button>
        <div
          class="identity flex items-center flex-1 min-w-0 flex-wrap gap-y-1"
        >
          <h1>{{ device.name }}</h1>
          <button v-if="deviceMessages(device).length" type="button"
            class="status-trigger" popovertarget="printer-alerts"
            :aria-label="status(device) + '，查看设备提醒'">
            <DeviceBadge :device="device" />
          </button>
          <DeviceBadge v-else :device="device" />
          <SyncBadge v-if="device.meshNode || device.meshQuality" :key="device.id" scope="设备"
            :label="sync.label"
            :warning="device.meshOnline === false || device.meshQuality?.slow"
            :note="sync.note" />
          <span id="history-status" class="contents" />
          <small v-if="demo">模拟数据</small>
        </div>
        <NewJobButton
          v-if="manage && !demo && device.canReprint"
          :key="device.id"
          :device="device"
          @queue="$emit('queue', device.id, $event)"
        />
      </div>
    </header>
    <div class="content" :key="device.id">
      <DeviceConnections :device="device" @connect="$emit('connect', $event)" />
      <div id="printer-alerts" popover="auto" role="dialog" aria-label="设备提醒">
        <div class="flex items-center justify-between mb-3">
          <strong>设备提醒</strong>
          <Button variant="ghost" size="sm" popovertarget="printer-alerts" popovertargetaction="hide">关闭</Button>
        </div>
        <p v-if="!deviceMessages(device).length">当前没有设备提醒</p>
        <p
        v-for="err in deviceMessages(device)"
        :key="err"
        class="error device-alert"
        :data-tone="cameraWarning(err) ? 'warning' : deviceTone(device)"
        role="alert"
      >
        {{ err }}
        </p>
      </div>
      <p v-if="disconnected" class="error device-alert" role="alert">
        看板正在重连 · 上次同步 {{ time(now)
        }}<template
          v-if="
            device.progress != null &&
            ['RUNNING', 'PAUSE'].includes(device.lastState || '')
          "
        >
          · 进度 {{ device.progress }}%</template
        >
        · 暂不可操作
      </p>
      <p v-else-if="!device.online" class="error device-alert" role="alert">
        {{
          device.meshOnline === false
            ? device.lastState
              ? status(device) +
                " · 上次同步 " +
                lastSnapshot(device) +
                "，暂不可操作"
              : "共享主机离线，暂时无法操作这台打印机"
            : device.connection === "offline"
              ? "设备连接已断开"
              : "等待新鲜遥测"
        }}
        <Button v-if="alternative" variant="link" size="inline"
          @click="$emit('connect', alternative.id)">切换到 {{ alternative.host }}</Button>
      </p>
      <div
        class="workspace printer-workspace"
        :class="{
          'tasks-only': !device.panels.length,
          'no-camera': !device.panels.includes('camera'),
        }"
      >
        <div class="stack" v-if="device.panels.length">
          <Camera
            v-if="device.panels.includes('camera')"
            :id="device.id"
            :via="device.meshVia"
            :stream="device.cameraStream"
            :open-frame="device.openFrame"
            :online="device.online"
            :demo="demo"
            :resolution="device.readings?.resolution"
          />
          <div
            v-if="device.kind === '3d'"
            class="printer-controls @container grid grid-cols-2 gap-3"
          >
            <PrinterSwitch
              v-if="manage && light"
              control="light"
              :id="device.id"
              :name="device.name"
              :mode="light"
              :online="device.online"
              :demo="demo"
            />
            <PrinterSwitch
              v-if="manage && sound != null"
              control="sound"
              :id="device.id"
              :name="device.name"
              :mode="sound ? '开' : '关'"
              :online="device.online"
              :demo="demo"
            />
            <PrinterSpeed
              v-if="manage && speedMode && device.jobId"
              :key="device.id + ':' + device.jobId"
              :id="device.id"
              :job-id="device.jobId"
              :mode="speedMode"
              :demo="demo"
            />
            <label
              class="browser-alert col-span-full flex cursor-pointer items-center gap-3 rounded-xl border bg-card px-4 py-2.5 text-sm font-semibold"
            >
              <BellRing :size="18" />
              <span
                >浏览器提醒<small>{{
                  enabled.has(device.id) && blocked
                    ? "请允许此页面播放声音"
                    : "暂停或打印完成时响铃"
                }}</small></span
              >
              <Switch
                aria-label="浏览器提醒"
                class="ms-auto"
                :model-value="enabled.has(device.id)"
                @update:model-value="toggle(device.id)"
              />
            </label>
          </div>
          <Card
            as="section"
            size="panel"
            v-if="device.panels.includes('temperature')"
            class="temperature-card"
            aria-label="当前 / 目标温度"
          >
            <div class="temps">
              <div v-for="{ key, pair, spec } in temperatureRows" :key="key">
                <div class="temp-label">
                  <component
                    :is="
                      key === 'bed'
                        ? Heater
                        : key === 'chamber'
                          ? Box
                          : Thermometer
                    "
                    aria-hidden="true"
                  />
                  {{ temp[key] }}<span v-if="spec">{{ spec }}</span>
                </div>
                <strong title="当前 / 目标温度"
                  >{{ pair[0] ?? "—" }}°<em>
                    / {{ pair[1] ?? "—" }}°</em
                  ></strong
                >
              </div>
              <span v-if="!temperatureRows.length" class="no-temps"
                >暂无温度信息</span
              >
            </div>
            <PrinterReadings
              v-if="device.online && device.readings"
              :info="device.readings"
              :camera="device.camera"
              :status="status(device)"
            />
          </Card>
          <Card
            as="section"
            size="panel"
            v-if="device.panels.includes('materials')"
            class="filament"
          >
            <h3><Spool />耗材与槽位</h3>
            <p v-if="!device.materials.length" class="muted">暂无槽位信息</p>
            <div class="tray" v-for="t in device.materials" :key="t.label">
              <i
                :class="{ used: t.active, empty: !t.color }"
                :style="{ '--filament': t.color ? '#' + t.color : undefined }"
                aria-hidden="true"
              />
              <div class="material min-w-0 wrap-anywhere">
                <template v-if="t.type && (t.colorName || t.color)">
                  <b>{{ t.colorName || "#" + t.color?.slice(0, 6) }}</b>
                  <span class="kind"> · {{ t.materialName || t.type }}</span>
                </template>
                <b v-else>{{
                  t.materialName || t.type || trayText[t.status]
                }}</b>
                <div>
                  {{ t.label
                  }}{{
                    device.manualExternal && t.label.startsWith("外置")
                      ? " · 手动"
                      : ""
                  }}
                  <small v-if="t.nozzle" :class="{ standby: !t.active }">
                    喷嘴 {{ t.nozzle }}{{ t.active ? " · 使用中" : "" }}
                  </small>
                  <small v-else-if="t.active">使用中</small>
                </div>
              </div>
              <em class="push">
                <template v-if="t.status === 'empty'">—</template>
                <template v-else-if="t.remaining != null"
                  >约 {{ t.remaining }}%</template
                >
                <template v-else-if="t.cachedRemaining != null"
                  >上次约 {{ t.cachedRemaining }}%</template
                >
                <template v-else>未知</template>
              </em>
            </div>
          </Card>
        </div>
        <PrintTask
          :key="device.id"
          @queue="$emit('queue', device.id, $event)"
          :device="device"
          :eta="eta"
          :now="now"
          :show-cost="manage"
          :can-reprint="manage && !demo && !!device.canReprint"
        />
      </div>
    </div>
  </main>
</template>
<style scoped>
.printer-page {
  --gap: clamp(0.875rem, 1.5vw, 1.375rem);
  --inset: clamp(1rem, 1.55vw, 1.5rem);
  --canvas: var(--background);
}
.printer-page .content,
.head-inner {
  width: min(94%, 1450px);
  margin-inline: auto;
}
.printer-page .content {
  padding: 0 0 2rem;
}
.printer-head {
  z-index: 4;
  position: sticky;
  top: 0;
  height: auto;
  padding: 0;
  background: var(--canvas);
  border: 0;
}
@supports (backdrop-filter: blur(1px)) {
  .printer-head {
    background: color-mix(in srgb, var(--canvas) 84%, transparent);
    backdrop-filter: saturate(1.4) blur(22px);
  }
}
.head-inner,
.identity {
  gap: 0.8rem;
}
.head-inner {
  padding-block: 1.125rem;
}
.printer-page:has(.job.large) .printer-head {
  z-index: 0;
}
:global(html:has(.printer-page .job.large)) {
  overflow: hidden;
}
.printer-head .icon {
  border-radius: 50%;
  background: var(--card);
  color: var(--foreground);
  width: 2.25rem;
  height: 2.25rem;
  box-shadow:
    0 1px 4px #142c580c,
    inset 0 0 0 1px var(--hairline);
}
.head-inner .menu {
  display: none;
}
.printer-head .icon:hover {
  background: var(--accent);
  color: var(--accent-foreground);
}
.printer-head .icon:hover svg {
  transform: none;
}
.back svg {
  width: 1.25rem;
  height: 1.25rem;
}
.identity h1 {
  font-size: clamp(1.38rem, 2vw, 1.8rem);
  letter-spacing: -0.032em;
  line-height: 1.25;
  font-weight: 680;
}
.identity .badge {
  border-radius: 2rem;
  padding: 0.29rem 0.67rem;
  flex: none;
  font-size: 0.79rem;
  font-weight: 590;
}
.identity small {
  padding: 0;
  color: var(--muted-foreground);
  background: none;
  font-weight: 450;
}
.status-trigger {
  display: inline-flex;
  padding: 0;
  background: transparent;
  border: none;
  border-radius: 2rem;
  cursor: pointer;
}
.status-trigger .badge::after { content: "⌄"; }
#printer-alerts {
  margin: auto;
  width: min(26rem, 92vw);
  max-height: 80dvh;
  padding: 1rem;
  color: var(--foreground);
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 1rem;
}
#printer-alerts::backdrop { background: #10204455; }
#printer-alerts p:last-child { margin-bottom: 0; }
.device-alert {
  margin: 0 0 var(--gap);
  overflow-wrap: anywhere;
}
.browser-alert small {
  display: block;
  color: var(--muted-foreground);
  background: none;
  padding: 0;
  font-size: 12px;
  font-weight: 400;
}
.printer-controls > .switch-tile:only-child {
  grid-column: 1 / -1;
  width: min(100%, max(184px, calc(50% - 6px)));
}
.printer-workspace {
  gap: var(--gap);
}
.printer-workspace > .task-list {
  grid-area: 1 / 1;
}
.printer-workspace section {
  border: none;
  border-radius: var(--panel-radius);
  box-shadow:
    var(--elevation),
    0 0 0 1px var(--border);
}
.temperature-card,
.filament {
  padding: var(--inset);
}
.temps {
  gap: 1rem 0.7rem;
}
.temp-label {
  font-size: 0.815rem;
  font-weight: 550;
  line-height: 1.55;
  color: var(--foreground);
  align-items: center;
  letter-spacing: 0.005em;
}
.temp-label svg {
  width: 1rem;
  height: 1rem;
  color: var(--accent-foreground);
}
.temp-label span {
  font-size: 0.71rem;
  color: var(--muted-foreground);
  font-weight: 450;
}
.temps strong {
  font-size: clamp(1.375rem, 1.85vw, 1.75rem);
  font-weight: 620;
  letter-spacing: -0.035em;
  line-height: 1.2;
  margin-top: 0.42rem;
}
.temps strong em {
  display: inline;
  font-size: 0.87rem;
  letter-spacing: 0;
  font-weight: 450;
}
.no-temps {
  grid-column: 1/-1;
}
.filament h3 {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  font-size: 1rem;
  letter-spacing: -0.012em;
  margin-bottom: 0.4rem;
}
.filament h3 svg {
  color: var(--accent-foreground);
  width: 1.15rem;
  height: 1.15rem;
}
.tray {
  padding: 0.84rem 0 0.84rem 0.25rem;
  gap: 0.86rem;
  border-color: var(--hairline);
  font-size: 0.91rem;
}
.tray:last-of-type {
  border: 0;
  padding-bottom: 0;
}
.tray i {
  width: 1.96rem;
  height: 1.96rem;
  display: grid;
  place-items: center;
  outline-offset: 3px;
}
.tray i:not(.empty) {
  border: 0;
  background:
    radial-gradient(ellipse at 40% 12%, #ffffff47, transparent 65%),
    var(--filament);
  box-shadow:
    inset 0 0 0 1px #0002,
    inset 0 -2px 4px #0001;
}
.tray i:not(.empty)::before {
  content: "";
  width: 31%;
  height: 31%;
  border-radius: 50%;
  background: var(--card);
  box-shadow:
    0 0 0 1px #0001,
    0 0 0 3px #ffffff30,
    0 0 0 4px #0000000d,
    0 0 0 6px #ffffff1a;
}
.tray small {
  white-space: nowrap;
  border-radius: 2rem;
  margin: 0;
  padding: 0 0.5rem;
  line-height: 1.25rem;
  font-size: 0.72rem;
}
.tray small.standby {
  background: var(--background);
  color: var(--muted-foreground);
  box-shadow: inset 0 0 0 1px var(--border);
}
.material b {
  font-weight: 600;
  line-height: 1.3;
}
.material .kind,
.material div,
.tray em {
  font-size: 0.775rem;
  color: var(--muted-foreground);
}
.material div {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.4rem;
  min-height: 1.35rem;
  margin-top: 0.1rem;
}
.tray em {
  white-space: nowrap;
}
@media (min-width: 741px) {
  .stack {
    gap: 0.875rem;
  }
  .temperature-card,
  .filament {
    padding-block: 0.875rem;
  }
  .tray {
    padding-block: 0.45rem;
  }
}
@media (max-width: 960px) {
  .head-inner .menu {
    display: flex;
  }
  .head-inner {
    gap: 0.55rem;
    min-height: 4.65rem;
  }
}
@media (max-width: 740px) {
  /* Interleave tasks below the same live camera without restarting the feed. */
  .printer-workspace .stack {
    display: contents;
  }
  .printer-workspace:not(.no-camera) > .task-list {
    grid-row: 2;
  }
  .printer-workspace.no-camera:has(.printer-controls) > .task-list {
    grid-row: 2;
  }
  .printer-workspace:not(.no-camera):has(.printer-controls) > .task-list {
    grid-row: 3;
  }
  .printer-page {
    --panel-radius: 1rem;
  }
  .head-inner {
    max-width: 570px;
    gap: 0.44rem;
    padding: 0.72rem 0;
  }
  .identity {
    gap: 0.2rem 0.45rem;
  }
  .identity h1 {
    font-size: 1.15rem;
    width: 100%;
    letter-spacing: -0.018em;
  }
  .identity .badge {
    font-size: 0.72rem;
    padding: 0;
    background: none;
  }
  .identity .badge i {
    width: 6px;
    height: 6px;
  }
  .printer-head .icon {
    width: 2.75rem;
    height: 2.75rem;
  }
  .printer-head .back {
    background: transparent;
    box-shadow: none;
    width: 2.25rem;
  }
  .identity small {
    font-size: 0.69rem;
  }
  .identity .badge {
    gap: 0.34rem;
  }
}
@media (prefers-reduced-transparency: reduce), (prefers-contrast: more) {
  .printer-head {
    background: var(--canvas);
    backdrop-filter: none;
  }
}
@media (prefers-contrast: more) {
  .printer-page {
    --muted-foreground: var(--foreground);
    --hairline: var(--muted-foreground);
  }
  .printer-workspace section {
    outline: 1px solid var(--foreground);
  }
}
</style>
