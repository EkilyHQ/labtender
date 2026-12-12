<script setup lang="ts">
import { computed } from "vue";
import {
  ChevronLeft,
  Menu,
  Moon,
  Sun,
  Clock3,
  Info,
  Box,
  Heater,
  Thermometer,
  Spool,
} from "lucide-vue-next";
import Camera from "./Camera.vue";
import PrinterReadings from "./PrinterReadings.vue";
import PrintTask from "./PrintTask.vue";
import {
  type Device,
  deviceMessages,
  status,
  issue,
  neutral,
  time,
  temps,
  temp,
  trayText,
} from "./devices";
const props = defineProps<{
  device: Device;
  demo: boolean;
  dark: boolean;
  timestamp: number;
  eta: string;
  backLabel: string;
}>();
defineEmits<{ theme: []; back: [] }>();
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
const temperatureRows = computed(() => {
  const device = props.device;
  const order = ["tool0", "tool1", "nozzle", "bed", "chamber"];
  return temps(device)
    .map(([key, pair]) => ({ key, pair, spec: nozzleSpec(device, key) }))
    .sort((a, b) => order.indexOf(a.key) - order.indexOf(b.key));
});
</script>
<template>
  <main class="printer-page">
    <header class="printer-head">
      <div class="head-inner">
        <button
          class="icon menu"
          aria-label="设备导航"
          popovertarget="navigation"
        >
          <Menu />
        </button>
        <button
          class="icon back"
          :aria-label="backLabel"
          @click="$emit('back')"
        >
          <ChevronLeft />
        </button>
        <div class="identity">
          <h1>{{ device.name }}</h1>
          <span
            class="badge"
            :class="{ warn: issue(device), neutral: neutral(device) }"
            :title="device.statusCode"
            ><i />{{ status(device) }}</span
          >
          <small v-if="demo">模拟数据</small>
          <span class="live push" :title="'上次上报 ' + time(device.updated)">
            <Clock3 /><span>{{ device.online ? "实时更新" : "上次上报" }}</span>
            {{ time(device.online ? timestamp : device.updated) }}
          </span>
        </div>
        <button
          class="icon theme"
          aria-label="切换主题"
          @click="$emit('theme')"
        >
          <Sun v-if="dark" /><Moon v-else />
        </button>
      </div>
    </header>
    <div class="content" :key="device.id">
      <p
        v-for="err in deviceMessages(device)"
        :key="err"
        class="error device-alert"
        role="alert"
      >
        {{ err }}
      </p>
      <p v-if="!device.online" class="error device-alert" role="alert">
        {{
          device.connection === "offline" ? "设备连接已断开" : "等待新鲜遥测"
        }}
      </p>
      <div class="workspace printer-workspace">
        <div class="stack">
          <Camera
            :id="device.id"
            :model="device.model"
            :online="device.online"
            :demo="demo"
            :lights="device.readings?.lights"
            :resolution="device.readings?.resolution"
          />
          <section class="temperature-card" aria-label="当前 / 目标温度">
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
          </section>
          <section class="filament">
            <h3><Spool />耗材与槽位</h3>
            <p v-if="!device.materials.length" class="muted">暂无槽位信息</p>
            <div class="tray" v-for="t in device.materials" :key="t.label">
              <i
                :class="{ used: t.active, empty: !t.color }"
                :style="{ '--filament': t.color ? '#' + t.color : undefined }"
                aria-hidden="true"
              />
              <div class="material">
                <b>{{ t.type || trayText[t.status] }}</b>
                <div>
                  {{ t.label
                  }}{{
                    device.model === "X2D" && t.label.startsWith("外置")
                      ? " · 手动配置"
                      : ""
                  }}
                </div>
              </div>
              <small v-if="t.active">使用中</small>
              <em v-if="device.model !== 'A1'" class="push">{{
                t.status === "empty"
                  ? "—"
                  : t.remaining == null
                    ? "余量未知"
                    : "约 " + t.remaining + "%"
              }}</em>
            </div>
            <p class="support" v-if="device.model === 'A1'">
              <Info />此设备不支持余量读取
            </p>
          </section>
        </div>
        <PrintTask :device="device" :eta="eta" />
      </div>
    </div>
  </main>
</template>
<style scoped>
.printer-page {
  min-width: 0;
  --gap: clamp(0.875rem, 1.5vw, 1.375rem);
  --inset: clamp(1rem, 1.55vw, 1.5rem);
  --panel-radius: 1.15rem;
  --hairline: color-mix(in srgb, var(--ink) 9%, transparent);
  --canvas: #f3f5f6;
  --bg: var(--canvas);
  --sub: #58696b;
  --ink: #172626;
  --green: #06775c;
  --pale: #e0f5eb;
  color: var(--ink);
  background: var(--canvas);
  font-family:
    -apple-system, BlinkMacSystemFont, "PingFang SC", system-ui, sans-serif;
  font-size: 0.875rem;
  font-optical-sizing: auto;
  -webkit-font-smoothing: antialiased;
}
.dark .printer-page {
  --canvas: #101515;
  --card: #1c2323;
  --ink: #f3f6f5;
  --sub: #b0bdbc;
  --green: #77e2bc;
  --pale: #203e35;
  --hairline: #ffffff1c;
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
  display: flex;
  align-items: center;
  gap: 0.8rem;
}
.head-inner {
  min-height: 5.25rem;
  padding-block: 1.125rem;
}
.identity {
  flex: 1;
  min-width: 0;
  flex-wrap: wrap;
  row-gap: 0.25rem;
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
  color: var(--ink);
  width: 2.25rem;
  height: 2.25rem;
  box-shadow:
    0 1px 4px #102d2710,
    inset 0 0 0 1px var(--hairline);
}
.head-inner .menu {
  display: none;
}
.printer-head .icon:hover {
  background: var(--pale);
  color: var(--green);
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
  color: var(--sub);
  background: none;
  font-weight: 450;
}
.live {
  font-size: 0.8rem;
  font-weight: 450;
  gap: 0.4rem;
  white-space: nowrap;
}
.live svg {
  width: 0.92rem;
  height: 0.92rem;
}
.device-alert {
  margin: 0 0 var(--gap);
  overflow-wrap: anywhere;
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
    0 1px 3px #142a2910,
    0 0 0 1px color-mix(in srgb, var(--ink) 4%, transparent);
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
  color: var(--ink);
  align-items: center;
  letter-spacing: 0.005em;
}
.temp-label svg {
  width: 1rem;
  height: 1rem;
  color: var(--green);
}
.temp-label span {
  font-size: 0.71rem;
  color: var(--sub);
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
  color: var(--green);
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
  border-radius: 2rem;
  margin: 0;
  padding: 0.15rem 0.5rem;
  font-size: 0.72rem;
}
.material {
  min-width: 0;
  overflow-wrap: anywhere;
}
.material b {
  font-weight: 600;
  line-height: 1.3;
}
.material div,
.tray em,
.support {
  font-size: 0.775rem;
  color: var(--sub);
}
.material div {
  margin-top: 0.1rem;
}
.tray em {
  white-space: nowrap;
}
.support {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  margin: 1.1rem 0 0;
  border-top: 1px solid var(--hairline);
  padding-top: 0.86rem;
}
.support svg {
  width: 0.9rem;
  height: 0.9rem;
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
  .support {
    margin-top: 0.625rem;
    padding-top: 0.5rem;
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
  .printer-workspace > .task-list {
    grid-row: 2;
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
  .identity .live {
    font-size: 0.72rem;
    margin: 0;
    gap: 0;
  }
  .identity small {
    font-size: 0.69rem;
  }
  .identity .badge {
    gap: 0.34rem;
  }
  .live svg,
  .live span {
    position: absolute;
    clip-path: inset(50%);
    width: 1px;
    height: 1px;
    overflow: hidden;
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
    --sub: var(--ink);
    --hairline: var(--sub);
  }
  .printer-workspace section {
    outline: 1px solid var(--ink);
  }
}
</style>
