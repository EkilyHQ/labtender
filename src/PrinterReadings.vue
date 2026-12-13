<script setup lang="ts">
import { computed } from "vue";
import { Fan } from "lucide-vue-next";
export type Readings = {
  speed?: { mode: string | null; percent: number | null };
  phase?: string;
  filePreparation?: number;
  changeStep?: number;
  wifiDbm?: number;
  fanLevels: Partial<Record<"part" | "hotend" | "aux" | "chamber", number>>;
  nozzles: {
    index: number | null;
    material: string | null;
    diameter: number | null;
    heatingEnabled: boolean | null;
  }[];
  feeding?: string;
  rfid?: string;
  amsEnvironment: {
    index: number;
    temperature: number | null;
    humidity: number | null;
  }[];
  lights: { chamber_light?: string; work_light?: string };
  promptSound?: boolean;
  printerRecording?: boolean;
  timelapse?: boolean;
  resolution?: string;
  firmwareUpdate?: string;
  healthAlerts?: number;
};
const props = defineProps<{
  info: Readings;
  camera?: boolean | null;
  status: string;
}>();
const fans = computed(() => {
  const labels = {
    part: "模型冷却",
    hotend: "热端散热",
    aux: "辅助冷却",
    chamber: "腔体排风",
  };
  return (Object.keys(labels) as (keyof typeof labels)[]).flatMap((key) => {
    const value = props.info.fanLevels[key];
    return value == null ? [] : [{ label: labels[key], value }];
  });
});
const details = computed(() => {
  const d = props.info,
    items = new Set<string>();
  if (
    d.phase &&
    d.phase !== props.status &&
    !(d.phase === "换料" && d.feeding === "换料中")
  )
    items.add(d.phase);
  if (d.filePreparation != null && d.filePreparation < 100)
    items.add("文件准备 " + d.filePreparation + "%");
  if (d.feeding && d.feeding !== "空闲" && d.feeding !== "识别 RFID")
    items.add("供料 · " + d.feeding);
  if (d.changeStep) items.add("换料步骤 " + d.changeStep);
  if (d.rfid === "读取中" || d.feeding === "识别 RFID")
    items.add("RFID 读取中");
  if (props.camera === false) items.add("相机暂不可用");
  if (d.printerRecording) items.add("机内录像开启");
  if (d.timelapse) items.add("延时摄影开启");
  if (d.firmwareUpdate && d.firmwareUpdate !== "空闲")
    items.add("固件" + d.firmwareUpdate);
  if (d.healthAlerts) items.add("设备健康提示 " + d.healthAlerts + " 条");
  return [...items];
});
</script>
<template>
  <div
    v-if="fans.length || info.amsEnvironment.length || details.length"
    class="readings"
  >
    <div v-if="fans.length" class="fans">
      <div v-for="fan in fans" :key="fan.label">
        <Fan aria-hidden="true" />{{ fan.label
        }}<b>{{ fan.value }}<span> / 15</span></b>
      </div>
    </div>
    <div
      class="environment"
      v-for="unit in info.amsEnvironment"
      :key="unit.index"
    >
      AMS {{ unit.index + 1 }}
      <b v-if="unit.temperature != null">{{ unit.temperature }} °C</b>
      <b v-if="unit.humidity != null">{{ unit.humidity }}% RH</b>
    </div>
    <div v-if="details.length" class="states">
      <span v-for="item in details" :key="item">{{ item }}</span>
    </div>
  </div>
</template>
<style scoped>
.readings {
  border-top: 1px solid var(--line);
  padding-top: 13px;
  margin-top: 14px;
  display: grid;
  gap: 12px;
  color: var(--sub);
  font-size: 12px;
}
.fans {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 9px 14px;
}
.fans div,
.environment,
.states {
  display: flex;
  align-items: center;
  gap: 5px;
}
.fans svg {
  width: 14px;
  height: 14px;
}
b {
  color: var(--ink);
  font-weight: 550;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.fans b {
  margin-left: auto;
}
.fans span {
  font-weight: 400;
  color: var(--sub);
}
.environment {
  gap: 14px;
}
.states {
  flex-wrap: wrap;
  gap: 6px 12px;
  color: var(--accent);
}
</style>
