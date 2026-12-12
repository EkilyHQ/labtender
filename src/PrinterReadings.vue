<script setup lang="ts">
import { computed, ref } from "vue";
import {
  Printer,
  Fan,
  Spool,
  Camera,
  Wifi,
  ChevronDown,
} from "lucide-vue-next";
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
const expanded = ref<Record<string, boolean>>({});
const join = (...items: (string | undefined | null)[]) =>
  items.filter(Boolean).join(" · ");
const toggle = (v?: boolean) => (v == null ? undefined : v ? "开启" : "关闭");
const groups = computed(() => {
  const d = props.info;
  const list: {
    icon: typeof Printer;
    name: string;
    items: [string, string][];
  }[] = [];
  function group(name: string, icon: typeof Printer) {
    const items: [string, string][] = [];
    list.push({ name, icon, items });
    return (key: string, v?: string) => {
      if (v) items.push([key, v]);
    };
  }
  const tool = group("打印与喷嘴", Printer);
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
  const air = group("风扇档位", Fan);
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
  const ams = group("供料系统", Spool);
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
  const camera = group("灯光与相机", Camera);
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
  const system = group("网络与维护", Wifi);
  if (d.wifiDbm != null) system("Wi-Fi", d.wifiDbm + " dBm");
  system("固件升级", d.firmwareUpdate);
  if (d.healthAlerts != null) system("设备健康提示", d.healthAlerts + " 条");
  return list.filter((x) => x.items.length);
});
</script>
<template>
  <section class="readings" v-if="groups.length">
    <h3 class="row">
      设备参数<span class="push">{{
        join(
          info.phase,
          info.wifiDbm != null ? "Wi-Fi " + info.wifiDbm + " dBm" : null,
        )
      }}</span>
    </h3>
    <div v-for="group in groups" :key="group.name" class="reading-group">
      <button
        type="button"
        :aria-expanded="!!expanded[group.name]"
        :aria-controls="'reading-' + group.name"
        @click="expanded[group.name] = !expanded[group.name]"
      >
        <component :is="group.icon" />{{ group.name
        }}<ChevronDown class="push chev" />
      </button>
      <div
        class="reading-body"
        :id="'reading-' + group.name"
        :inert="!expanded[group.name]"
      >
        <div>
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
  padding: 0;
  overflow: hidden;
  --inset: 20px;
}
h3 span {
  font-size: 12px;
  font-weight: 400;
  text-align: right;
  color: var(--sub);
  max-width: 66%;
  overflow-wrap: anywhere;
}
h3 {
  padding: 16px var(--inset) 12px;
}
.reading-group {
  border-top: 1px solid var(--line);
}
button {
  display: flex;
  align-items: center;
  width: 100%;
  gap: 10px;
  padding: 13px var(--inset);
  font-weight: 550;
  font-size: 14px;
}
button svg {
  color: var(--green);
  width: 16px;
  height: 16px;
}
.chev {
  color: var(--sub);
}
button:hover,
button[aria-expanded="true"] {
  background: color-mix(in srgb, var(--pale) 40%, var(--card));
}
button[aria-expanded="true"] .chev {
  transform: rotate(180deg);
}
.reading-body {
  display: grid;
  grid-template-rows: 1fr;
}
.reading-body > div {
  min-height: 0;
  overflow: hidden;
}
.reading-body[inert] {
  grid-template-rows: 0fr;
  opacity: 0;
  visibility: hidden;
}
dl {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 10px 14px;
  margin: 0;
  padding: 14px var(--inset);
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
@media (max-width: 1150px) {
  .readings {
    --inset: 15px;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .reading-body {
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
