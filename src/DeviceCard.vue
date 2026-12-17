<script setup lang="ts">
import { computed } from "vue";
import {
  Activity,
  Network,
  TriangleAlert,
  Clock3,
  Layers3,
  Timer,
  Unplug,
} from "lucide-vue-next";
import CncArt from "./CncArt.vue";
import DeviceBadge from "./DeviceBadge.vue";
import JobThumbnail from "./JobThumbnail.vue";
import MetricList from "./MetricList.vue";
import PhotoArt from "./PhotoArt.vue";
import PrinterArt from "./PrinterArt.vue";
import {
  active,
  pauseEta,
  type Device,
  cameraWarning,
  deviceMessages,
  deviceTone,
  jobUrl,
  media,
  ribbon,
  speed,
  time,
} from "./devices";

const props = defineProps<{ device: Device; eta: string }>();
const warning = computed(() =>
  props.device.kind === "3d"
    ? deviceMessages(props.device).find(cameraWarning)
    : undefined,
);
const message = computed(() =>
  deviceMessages(props.device).find((m) => m !== warning.value),
);
const category = computed(() => {
  const p = props.device;
  if (p.kind === "generic") return p.categoryLabel;
  if (p.kind === "cnc") return "数控机床";
  return p.kind === "photo" ? "照片打印机" : "3D 打印机";
});
const subtitle = computed(() => {
  const p = props.device;
  if (p.meshOnline === false)
    return p.updated ? "上次上报 " + time(p.updated) : "暂时无法获取状态";
  if (p.kind === "cnc") return p.online ? "正在接收广播" : "未收到近期广播";
  if (!p.online) return "上次上报 " + time(p.updated);
  if (p.kind === "generic")
    return p.templateName + " · 上报 " + time(p.updated);
  if (p.kind === "photo") {
    const availability =
      p.accepting == null
        ? "等待上报"
        : p.accepting
          ? "可接收任务"
          : "暂停接收任务";
    const message =
      p.message && !["Ready", "Printing"].includes(p.message) ? p.message : "";
    return [message, availability, p.resolution].filter(Boolean).join(" · ");
  }
  if (p.calibration && p.state !== "IDLE") return "自动校准";
  return p.state === "IDLE" ? "" : p.task || "任务名未知";
});
</script>

<template>
  <button
    class="device"
    :class="{
      'printer-card': device.kind === '3d',
      'generic-card': device.kind === 'generic',
    }"
    :data-tone="deviceTone(device)"
  >
    <div class="top">
      <div class="identity">
        <div class="row">
          <DeviceBadge :device="device" />
          <span
            v-if="warning"
            class="camera-warning"
            :title="warning"
            role="img"
            :aria-label="warning"
            ><TriangleAlert :size="14" aria-hidden="true" /><span
              >告警</span
            ></span
          >
          <span class="kind">{{ category }}</span>
          <span v-if="device.meshHost" class="host" :title="device.meshHost">
            <Network :size="13" aria-hidden="true" />
            <span>{{ device.meshHost }}</span>
          </span>
        </div>
        <h2 :title="device.name">{{ device.nativeName ?? device.name }}</h2>
        <div class="sub" v-if="subtitle" :title="subtitle">{{ subtitle }}</div>
      </div>
      <div class="art">
        <Activity
          v-if="device.kind === 'generic'"
          aria-hidden="true"
          class="sensor"
        />
        <CncArt v-else-if="device.kind === 'cnc'" />
        <PhotoArt v-else-if="device.kind === 'photo'" />
        <JobThumbnail
          v-else-if="device.jobId"
          :key="device.jobId"
          :base="jobUrl(device)"
          :open-frame="device.openFrame"
        />
        <PrinterArt v-else :open-frame="device.openFrame" />
      </div>
    </div>
    <div v-if="message" class="error">
      {{ message }}
    </div>
    <MetricList
      v-if="device.kind === 'generic'"
      :items="device.metrics?.slice(0, 3) ?? []"
      compact
    />
    <div v-else-if="device.kind === 'cnc'" class="facts">
      <div>
        设备上报<strong>{{ device.online ? device.state : "—" }}</strong>
      </div>
      <div>
        最近上报<strong>{{ time(device.updated) }}</strong>
      </div>
      <div>连接方式<strong>UDP</strong></div>
    </div>
    <div v-else-if="device.kind === 'photo'" class="facts">
      <div>
        队列<strong>{{ device.queue ?? "—" }}</strong>
      </div>
      <div>
        相纸<strong>{{ media(device) }}</strong>
      </div>
      <div>
        色带<strong>{{ ribbon(device) }}</strong>
      </div>
    </div>
    <div
      v-else-if="device.online && (active(device) || device.state === 'FINISH')"
      class="progress"
    >
      <div class="row">
        <b>{{ device.progress == null ? "—" : device.progress + "%" }}</b>
        <span
          class="speed-mode"
          v-if="speed(device)"
          title="打印速度模式与倍率"
          >{{ speed(device) }}</span
        >
        <span v-if="!device.calibration" class="layers"
          ><Layers3 aria-hidden="true" />{{ device.layer ?? "—" }} /
          {{ device.layers ?? "—" }} 层</span
        >
        <span class="finish push" v-if="eta"
          ><Clock3 aria-hidden="true" />预计 {{ eta }} 完成</span
        >
      </div>
      <div class="track">
        <div :style="{ width: (device.progress ?? 0) + '%' }" />
      </div>
      <div v-if="pauseEta(device)" class="pause-eta">
        {{ pauseEta(device) }}
      </div>
    </div>
    <div
      v-else-if="!device.online || device.state === 'IDLE'"
      class="placeholder"
    >
      <template v-if="!device.online"
        ><Unplug aria-hidden="true" />{{
          device.meshOnline === false ? "等待主机重新连接" : "等待重新连接"
        }}</template
      >
      <template v-else><Timer aria-hidden="true" />等待下一次打印</template>
    </div>
  </button>
</template>
<style scoped>
.device {
  --pad: clamp(16px, 1.55vw, 24px);
  container-type: inline-size;
  display: flex;
  flex-direction: column;
  align-items: stretch;
  width: 100%;
  gap: 17px;
  min-width: 0;
  padding: var(--pad);
  border: 1px solid var(--line);
  background: var(--card);
  color: var(--ink);
  border-radius: var(--panel-radius);
  box-shadow: var(--elevation);
}
.top {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 32%;
  align-items: start;
  gap: 8px;
}
.identity {
  min-width: 0;
}
.identity .row {
  gap: 10px;
  flex-wrap: wrap;
  row-gap: 4px;
}
.identity .row:has(.camera-warning, .host) {
  flex-wrap: nowrap;
}
.camera-warning {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 4px;
  background: var(--amber);
  color: var(--alert);
  border-radius: var(--panel-radius);
  padding: 4px 8px;
  font-size: 12px;
  font-weight: 570;
}
@container (max-width: 355px) {
  .camera-warning span {
    display: none;
  }
  .camera-warning {
    align-self: stretch;
    padding: 0 6px;
  }
}
.host {
  display: flex;
  align-items: center;
  min-width: 0;
  gap: 4px;
  color: var(--sub);
  font-size: 12px;
}
.host svg {
  flex-shrink: 0;
}
.host span {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
@container (max-width: 390px) {
  .identity .row:has(.host) .kind {
    display: none;
  }
}
.kind {
  color: var(--sub);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
h2 {
  margin: 13px 0 3px;
  font-size: clamp(19px, 5cqi, 25px);
  line-height: 1.25;
  letter-spacing: -0.028em;
  font-weight: 670;
}
.sub {
  font-size: 14px;
  color: var(--sub);
  white-space: nowrap;
  text-overflow: ellipsis;
  overflow: hidden;
}
.art {
  display: grid;
  place-items: center;
  grid-template: minmax(0, 1fr) / minmax(0, 1fr);
  width: 100%;
  height: clamp(96px, 24cqi, 125px);
  position: relative;
  isolation: isolate;
}
.art::before {
  content: "";
  position: absolute;
  inset: -12px -10px -8px -20px;
  background: radial-gradient(
      circle at 50% 50%,
      var(--grid-dot) 0.85px,
      transparent 1px
    )
    center / 10px 10px;
  mask-image: radial-gradient(ellipse, black 22%, transparent 74%);
  z-index: -1;
}
.art > svg {
  width: 100%;
  height: 100%;
  position: absolute;
}
.art > .sensor {
  width: 45%;
  color: var(--accent);
  stroke-width: 1.5;
}
.facts,
.placeholder,
.progress {
  margin-top: auto;
  min-height: max(64px, 4rem);
  border-top: 1px solid var(--line);
  padding-top: 13px;
}
.facts {
  display: grid;
  grid-template-columns: 1fr 1.25fr 0.9fr;
  gap: 8px;
  color: var(--sub);
  font-size: 13px;
}
.facts > div {
  min-width: 0;
}
.facts strong {
  margin-top: 3px;
  font-weight: 630;
  font-size: clamp(16px, 4cqi, 19px);
  white-space: normal;
  overflow-wrap: anywhere;
  line-height: 1.3;
}
.progress {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 10px;
}
.progress .row {
  font-size: 13px;
  color: var(--sub);
  column-gap: clamp(8px, 2.5cqi, 16px);
}
.progress b {
  font-size: clamp(22px, 5.5cqi, 28px);
  font-weight: 680;
  letter-spacing: -0.035em;
  color: var(--ink);
  line-height: 1.2;
}
.layers,
.finish,
.placeholder {
  display: flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
}
.progress .speed-mode {
  margin: 0;
}
.progress svg {
  width: 15px;
  height: 15px;
}
.progress .track {
  margin: 0;
  height: 7px;
}
.placeholder {
  gap: 8px;
  color: var(--sub);
}
.error {
  overflow-wrap: anywhere;
}
@container (max-width: 405px) {
  .progress .row,
  .sub {
    font-size: 12px;
  }
  .progress svg {
    display: none;
  }
  .progress .speed-mode {
    font-size: 11px;
  }
  .identity .row {
    gap: 6px;
  }
  h2 {
    margin-top: 10px;
    font-size: 18px;
  }
}
@container (max-width: 334px) {
  .layers {
    margin-left: auto;
  }
  .finish {
    width: 100%;
    justify-content: flex-end;
  }
  .finish svg {
    display: block;
  }
  .top {
    grid-template-columns: minmax(0, 1fr) 29%;
  }
  .facts {
    font-size: 12px;
  }
  h2 {
    font-size: 17px;
  }
}
@media (max-width: 740px) {
  .device {
    gap: 12px;
  }
  .facts,
  .placeholder,
  .progress {
    padding-top: 10px;
    min-height: 0;
  }
}
@media (hover: hover) {
  .device:hover {
    border-color: var(--field-focus);
    box-shadow: var(--hover-elevation);
  }
}
</style>
