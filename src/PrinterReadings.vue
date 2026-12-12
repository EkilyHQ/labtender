<script setup lang="ts">
import { computed, ref } from "vue";
import { Activity, ChevronDown } from "lucide-vue-next";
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
  printerRecording?: boolean;
  timelapse?: boolean;
  resolution?: string;
  firmwareUpdate?: string;
  healthAlerts?: number;
};
const props = defineProps<{ info: Readings; camera?: boolean | null }>();
const expanded = ref(false);
const join = (...items: (string | undefined | null)[]) =>
  items.filter(Boolean).join(" · ");
const toggle = (v?: boolean) => (v == null ? undefined : v ? "开启" : "关闭");
const groups = computed(() => {
  const d = props.info;
  const list: { name: string; items: [string, string][] }[] = [];
  function group(name: string) {
    const items: [string, string][] = [];
    list.push({ name, items });
    return (key: string, v?: string) => {
      if (v) items.push([key, v]);
    };
  }
  const tool = group("打印与喷嘴");
  tool("打印阶段", d.phase);
  if (d.filePreparation != null) tool("文件准备", d.filePreparation + "%");
  for (const n of d.nozzles)
    tool(
      n.index == null ? "喷嘴" : "喷嘴 " + (n.index + 1),
      join(
        n.material,
        n.diameter ? n.diameter + " mm" : null,
        n.heatingEnabled == null
          ? null
          : n.heatingEnabled
            ? "温控开启"
            : "温控关闭",
      ),
    );
  const air = group("风扇档位");
  for (const key of ["part", "hotend", "aux", "chamber"] as const) {
    const level = d.fanLevels[key];
    if (level != null)
      air(
        {
          part: "模型冷却",
          hotend: "热端散热",
          aux: "辅助冷却",
          chamber: "腔体排风",
        }[key],
        level + " / 15",
      );
  }
  const ams = group("供料系统");
  ams("送料状态", d.feeding);
  if (d.changeStep) ams("换料子阶段", "步骤 " + d.changeStep);
  ams("RFID", d.rfid);
  for (const unit of d.amsEnvironment)
    ams(
      "AMS " + (unit.index + 1),
      join(
        unit.temperature != null ? unit.temperature + " °C" : null,
        unit.humidity != null ? unit.humidity + "% RH" : null,
      ),
    );
  const camera = group("灯光与相机");
  camera("机内灯", d.lights.chamber_light);
  camera("工作灯", d.lights.work_light);
  camera(
    "相机检测",
    join(
      props.camera == null ? null : props.camera ? "可用" : "暂不可用",
      d.resolution,
    ),
  );
  camera("机内录像", toggle(d.printerRecording));
  camera("延时摄影", toggle(d.timelapse));
  const system = group("网络与维护");
  if (d.wifiDbm != null) system("Wi-Fi", d.wifiDbm + " dBm");
  system("固件升级", d.firmwareUpdate);
  if (d.healthAlerts != null) system("设备健康提示", d.healthAlerts + " 条");
  return list.filter((x) => x.items.length);
});
</script>
<template>
  <section class="readings" v-if="groups.length">
    <button
      type="button"
      :aria-expanded="expanded"
      aria-controls="printer-readings"
      @click="expanded = !expanded"
    >
      <Activity />设备参数
      <span class="push muted">{{
        join(
          info.phase,
          info.wifiDbm != null ? "Wi-Fi " + info.wifiDbm + " dBm" : null,
        )
      }}</span><ChevronDown class="chev" />
    </button>
    <div class="fold" id="printer-readings" :inert="!expanded">
      <div class="grid-data">
        <div v-for="group in groups" :key="group.name">
          <h4>{{ group.name }}</h4>
          <dl>
            <template v-for="[k, v] in group.items" :key="k"
              ><dt>{{ k }}</dt>
              <dd>{{ v }}</dd></template
            >
          </dl>
        </div>
      </div>
    </div>
  </section>
</template>
<style scoped>
.readings {
  grid-column: 1/-1;
  padding: 0;
  container-type: inline-size;
  overflow: hidden;
}
button {
  display: flex;
  width: 100%;
  align-items: center;
  gap: 10px;
  padding: 16px 21px;
  font-size: 16px;
  font-weight: 650;
}
button span {
  font-weight: 400;
  text-align: right;
}
button svg {
  color: var(--green);
  flex: none;
}
button:hover {
  background: color-mix(in srgb, var(--pale) 32%, var(--card));
}
button[aria-expanded="true"] .chev {
  transform: rotate(180deg);
}
.fold {
  display: grid;
  grid-template-rows: 1fr;
  overflow: hidden;
}
.fold[inert] {
  grid-template-rows: 0fr;
  opacity: 0;
  visibility: hidden;
}
.grid-data {
  display: grid;
  min-height: 0;
  grid-template-columns: repeat(auto-fit, minmax(194px, 1fr));
}
.grid-data > div {
  padding: 16px 14px;
  border-top: 1px solid var(--line);
  min-width: 0;
}
h4 {
  margin: 0 0 12px;
  color: var(--green);
  font-size: 14px;
}
dl {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 8px;
  margin: 0;
  font-size: 13px;
}
dt {
  color: var(--sub);
}
dd {
  margin: 0;
  text-align: right;
  overflow-wrap: anywhere;
  font-weight: 500;
}
@container (max-width:480px) {
  button {
    padding: 14px;
    gap: 6px;
    font-size: 15px;
  }
  button span {
    font-size: 12px;
  }
  .grid-data > div {
    padding: 14px;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .fold {
    transition:
      grid-template-rows 0.23s ease,
      opacity 0.2s,
      visibility 0.23s;
  }
  .chev {
    transition: transform 0.23s ease;
  }
}
</style>
