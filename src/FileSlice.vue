<script setup lang="ts">
import { computed } from "vue";
import {
  ChevronDown,
  SlidersHorizontal,
  Spool,
  CircleAlert,
} from "@lucide/vue";
import {
  type SliceInfo,
  type SliceFilament,
  nozzleTitle,
  temperature,
} from "./fileLibrary";
import { colorName } from "./filamentColors";
import { duration } from "./devices";
const props = defineProps<{ info: SliceInfo; embedded?: boolean }>();
const patterns: Record<string, string> = {
  grid: "网格",
  gyroid: "螺旋体",
  cubic: "立方体",
  crosshatch: "交叉线",
  rectilinear: "直线",
  triangles: "三角形",
  honeycomb: "蜂窝",
  concentric: "同心",
  line: "线形",
  adaptivecubic: "自适应立方体",
};
const brims: Record<string, string> = {
  no_brim: "关闭",
  auto_brim: "自动",
  outer_only: "仅外侧",
  inner_only: "仅内侧",
  outer_and_inner: "内外两侧",
  brim_ears: "鼠耳",
};
type Fact = [string, string];
const measure = (n?: number, unit = "") => (n == null ? "" : n + unit);
const enabled = (v?: boolean) => (v == null ? "" : v ? "开启" : "关闭");
const join = (...values: (string | undefined)[]) =>
  values.filter(Boolean).join(" · ");
const specs = computed(() => {
  const s = props.info;
  const rows: Fact[] = [
    ["目标机型", s.model || ""],
    ["打印板", s.bed || ""],
  ];
  for (const n of s.nozzles ?? [])
    rows.push([
      "喷嘴" + (n.number != null ? " " + n.number : ""),
      nozzleTitle(n),
    ]);
  rows.push(
    ["层高", measure(s.layerHeight, " mm")],
    ["首层层高", measure(s.firstLayerHeight, " mm")],
    ["总层数", measure(s.layers, " 层")],
    ["打印高度", measure(s.height, " mm")],
    ["预计时长", s.seconds ? duration(Math.ceil(s.seconds / 60)) : ""],
    ["预计用量", measure(s.grams, " g")],
  );
  return rows.filter(([, value]) => value);
});
const process = computed(() => {
  const s = props.info;
  const rows: Fact[] = [
    [
      "填充",
      join(
        measure(s.density, "%"),
        s.infill &&
          (Object.hasOwn(patterns, s.infill) ? patterns[s.infill] : s.infill),
      ),
    ],
    ["墙层数", measure(s.walls, " 层")],
    ["顶壳", measure(s.topLayers, " 层")],
    ["底壳", measure(s.bottomLayers, " 层")],
    ["支撑", enabled(s.support)],
    ["擦料塔", enabled(s.primeTower)],
    [
      "围边",
      s.brim && Object.hasOwn(brims, s.brim) ? brims[s.brim] : s.brim || "",
    ],
    ["工艺预设", s.printProfile || ""],
  ];
  return rows.filter(([, value]) => value);
});
function usage(f: SliceFilament) {
  return f.support && f.object
    ? "模型和支撑"
    : f.support
      ? "支撑"
      : f.object
        ? "模型"
        : "";
}
function material(f: SliceFilament) {
  return join(
    f.materialName || f.type,
    f.profile,
    f.colorNumber && "色号 " + f.colorNumber,
    f.colorName && f.color ? "#" + f.color : "",
  );
}
</script>
<template>
  <div
    class="slice min-w-0 text-xs tabular-nums"
    role="region"
    aria-label="切片参数"
  >
    <h3 v-if="!embedded"><SlidersHorizontal aria-hidden="true" />切片参数</h3>
    <dl class="grid" v-if="specs.length">
      <div v-for="([k, v], index) in specs" :key="index">
        <dt>{{ k }}</dt>
        <dd>{{ v }}</dd>
      </div>
    </dl>
    <template v-if="info.filaments?.length">
      <h3 class="separator">
        <Spool aria-hidden="true" />耗材明细<span
          >{{ info.filaments.length }} 种</span
        >
      </h3>
      <ul>
        <li v-for="(f, i) in info.filaments" :key="i">
          <span
            class="dot w-6 h-6 flex-none rounded-full"
            :class="{ unknown: !f.color }"
            :style="{ backgroundColor: f.color ? '#' + f.color : undefined }"
            aria-hidden="true"
          ></span>
          <div class="material min-w-0 flex-1 text-muted-foreground">
            <div class="heading flex-wrap">
              <b>{{ colorName(f) }}</b>
              <span
                class="number px-1.5 py-0.5 bg-accent text-accent-foreground font-semibold"
                v-if="f.nozzle"
                >喷嘴 {{ f.nozzle }}</span
              ><span v-if="usage(f)" class="usage">{{ usage(f) }}</span>
              <strong>{{
                join(measure(f.grams, " g"), measure(f.meters, " m"))
              }}</strong>
            </div>
            <div>{{ material(f) }}</div>
            <div>
              {{
                join(
                  measure(f.diameter, " mm"),
                  temperature(
                    "喷嘴",
                    f.nozzleTemperature,
                    f.firstNozzleTemperature,
                  ),
                  temperature("热床", f.bedTemperature, f.firstBedTemperature),
                )
              }}
            </div>
            <p v-if="f.projectType">
              <CircleAlert aria-hidden="true" />项目材料为
              {{ f.projectType }}，本盘为 {{ f.type }}，无法通过重打校验。
            </p>
          </div>
        </li>
      </ul>
    </template>
    <details class="separator" v-if="process.length" open>
      <summary>工艺参数<ChevronDown aria-hidden="true" /></summary>
      <dl class="grid">
        <div
          v-for="[k, v] in process"
          :key="k"
          :class="{ wide: k === '工艺预设' }"
        >
          <dt>{{ k }}</dt>
          <dd>{{ v }}</dd>
        </div>
      </dl>
    </details>
  </div>
</template>
<style scoped>
.slice {
  container: specs / inline-size;
}
h3,
summary,
.heading,
p {
  display: flex;
  align-items: center;
  gap: 7px;
}
h3,
summary {
  font-size: 14px;
  font-weight: 620;
  margin: 0;
}
svg {
  width: 16px;
  height: 16px;
  flex: none;
}
h3 svg {
  color: var(--accent-foreground);
}
h3 span {
  color: var(--muted-foreground);
  font-size: 12px;
  font-weight: 450;
}
.grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 14px;
  margin: 13px 0 0;
}
.grid div {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}
.grid:first-child {
  margin-top: 0;
}
.wide {
  grid-column: 1/-1;
}
dt {
  color: var(--muted-foreground);
  font-size: 12px;
  flex: none;
}
dd {
  margin: 0;
  font-weight: 550;
}
.separator {
  border-top: 1px solid var(--hairline);
  margin-top: 16px;
  padding-top: 14px;
}
ul {
  margin: 0;
  padding: 0;
  list-style: none;
}
li {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding-top: 13px;
}
li + li {
  border-top: 1px solid var(--hairline);
  margin-top: 11px;
}
.dot {
  box-shadow: inset 0 0 0 1px
    color-mix(in srgb, var(--foreground) 18%, transparent);
}
.dot.unknown {
  background: repeating-linear-gradient(
    135deg,
    var(--muted) 0 3px,
    var(--border) 3px 5px
  );
}
.material {
  font-size: 12px;
  line-height: 1.65;
}
.material > div + div {
  margin-top: 2px;
}
.heading {
  gap: 4px 7px;
  line-height: 1.45;
}
.heading b {
  font-size: 14px;
  color: var(--foreground);
  font-weight: 620;
}
.number {
  border-radius: 6px;
  font-size: 11px;
}
strong {
  color: var(--foreground);
  margin: 0 0 0 auto;
  font-size: 13px;
  font-weight: 600;
  white-space: normal;
}
p {
  margin: 6px 0 0;
  color: var(--warning);
  font-size: 12px;
  line-height: 1.55;
  align-items: flex-start;
}
p svg {
  margin-top: 2px;
  width: 14px;
  height: 14px;
}
summary {
  cursor: pointer;
  justify-content: space-between;
  list-style: none;
}
summary::-webkit-details-marker {
  display: none;
}
summary svg {
  color: var(--muted-foreground);
}
details:not([open]) svg {
  transform: rotate(-90deg);
}
@container specs (max-width:393px) {
  .grid {
    gap: 10px 12px;
  }
  .grid div {
    flex-direction: column;
    gap: 2px;
  }
  strong {
    font-size: 12px;
  }
}
@container specs (max-width:290px) {
  .dot {
    width: 18px;
    height: 18px;
  }
  li {
    gap: 7px;
  }
  .grid {
    font-size: 12px;
  }
}
</style>
