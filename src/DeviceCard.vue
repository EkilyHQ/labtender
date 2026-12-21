<script setup lang="ts">
import { Progress } from "@/components/ui/progress";
import { Card } from "@/components/ui/card";
import { computed } from "vue";
import {
  Activity,
  Network,
  TriangleAlert,
  Clock3,
  Layers3,
  Timer,
  Unplug,
} from "@lucide/vue";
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
  <Card
    as="button"
    size="panel"
    class="device @container flex w-full flex-col items-stretch gap-4 p-[var(--pad)]"
    :class="{
      'printer-card': device.kind === '3d',
      'generic-card': device.kind === 'generic',
    }"
    :data-tone="deviceTone(device)"
  >
    <div class="top grid grid-cols-[minmax(0,1fr)_32%] items-start gap-2">
      <div class="identity min-w-0">
        <div class="row">
          <DeviceBadge :device="device" />
          <span
            v-if="warning"
            class="camera-warning inline-flex flex-none items-center gap-1 bg-warning-soft text-warning rounded-xl px-2 py-1 text-2xs"
            :title="warning"
            role="img"
            :aria-label="warning"
            ><TriangleAlert :size="14" aria-hidden="true" /><span
              >告警</span
            ></span
          >
          <span class="kind">{{ category }}</span>
          <span
            v-if="device.meshHost"
            class="host flex items-center min-w-0 gap-1 text-muted-foreground text-2xs"
            :title="device.meshHost"
          >
            <Network :size="13" aria-hidden="true" />
            <span>{{ device.meshHost }}</span>
          </span>
        </div>
        <h2 :title="device.name">{{ device.nativeName ?? device.name }}</h2>
        <div class="sub" v-if="subtitle" :title="subtitle">{{ subtitle }}</div>
      </div>
      <div class="art grid place-items-center w-full relative">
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
    <div
      v-else-if="device.kind === 'cnc'"
      class="facts mt-auto border-t border-t-border grid gap-2 text-muted-foreground text-xs"
    >
      <div>
        设备上报<strong>{{ device.online ? device.state : "—" }}</strong>
      </div>
      <div>
        最近上报<strong>{{ time(device.updated) }}</strong>
      </div>
      <div>连接方式<strong>UDP</strong></div>
    </div>
    <div
      v-else-if="device.kind === 'photo'"
      class="facts mt-auto border-t border-t-border grid gap-2 text-muted-foreground text-xs"
    >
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
      class="progress mt-auto border-t border-t-border flex flex-col justify-between gap-2.5"
    >
      <div class="row">
        <b>{{ device.progress == null ? "—" : device.progress + "%" }}</b>
        <span
          class="speed-mode"
          v-if="speed(device)"
          title="打印速度模式与倍率"
          >{{ speed(device) }}</span
        >
        <span
          v-if="!device.calibration"
          class="layers flex items-center whitespace-nowrap"
          ><Layers3 aria-hidden="true" />{{ device.layer ?? "—" }} /
          {{ device.layers ?? "—" }} 层</span
        >
        <span class="finish push flex items-center whitespace-nowrap" v-if="eta"
          ><Clock3 aria-hidden="true" />预计 {{ eta }} 完成</span
        >
      </div>
      <Progress
        class="h-[7px]"
        aria-hidden="true"
        :model-value="device.progress ?? 0"
      />
      <div v-if="pauseEta(device)" class="pause-eta">
        {{ pauseEta(device) }}
      </div>
    </div>
    <div
      v-else-if="!device.online || device.state === 'IDLE'"
      class="placeholder mt-auto border-t border-t-border flex items-center whitespace-nowrap gap-2 text-muted-foreground"
    >
      <template v-if="!device.online"
        ><Unplug aria-hidden="true" />{{
          device.meshOnline === false ? "等待主机重新连接" : "等待重新连接"
        }}</template
      >
      <template v-else><Timer aria-hidden="true" />等待下一次打印</template>
    </div>
  </Card>
</template>
<style scoped>
.device {
  --pad: clamp(16px, 1.55vw, 24px);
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
  color: var(--muted-foreground);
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
  color: var(--muted-foreground);
  white-space: nowrap;
  text-overflow: ellipsis;
  overflow: hidden;
}
.art {
  grid-template: minmax(0, 1fr) / minmax(0, 1fr);
  height: clamp(96px, 24cqi, 125px);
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
  color: var(--accent-foreground);
  stroke-width: 1.5;
}
.facts,
.placeholder,
.progress {
  min-height: max(64px, 4rem);
  padding-top: 13px;
}
.facts {
  grid-template-columns: 1fr 1.25fr 0.9fr;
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
.progress .row {
  font-size: 13px;
  color: var(--muted-foreground);
  column-gap: clamp(8px, 2.5cqi, 16px);
}
.progress b {
  font-size: clamp(22px, 5.5cqi, 28px);
  font-weight: 680;
  letter-spacing: -0.035em;
  color: var(--foreground);
  line-height: 1.2;
}
.layers,
.finish,
.placeholder {
  gap: 5px;
}
.progress .speed-mode {
  margin: 0;
}
.progress svg {
  width: 15px;
  height: 15px;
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
    border-color: var(--ring);
    box-shadow: var(--hover-elevation);
  }
}
</style>
