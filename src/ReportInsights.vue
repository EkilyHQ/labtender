<script setup lang="ts">
import { computed, ref } from "vue";
import { duration, weight, type Extra } from "./studioReport";
const props = defineProps<{
  x: Extra;
  total: number | null;
  finished: number;
  partial: boolean;
}>();
const site = ref(false);
const sum = (a: number[]) => a.reduce((s, n) => s + n, 0);
const pct = (n: number, d: number) =>
  d ? ((100 * n) / d).toFixed(1) + "%" : "未知";
const rows = computed(() => {
  if (!site.value) return props.x.ranks;
  const groups = new Map<string, Extra["ranks"][number]>();
  for (const r of props.x.ranks) {
    const a = groups.get(r.site);
    if (!a) groups.set(r.site, { ...r, name: r.site });
    else {
      for (const k of ["finished", "count", "weighed", "timed"] as const)
        a[k] += r[k];
      for (const k of ["seconds", "grams"] as const)
        if (r[k] != null) a[k] = (a[k] ?? 0) + r[k];
    }
  }
  return [...groups.values()].sort((a, b) => b.finished - a.finished);
});
const night = computed(
  () => [...props.x.ranks].sort((a, b) => (b.night ?? 0) - (a.night ?? 0))[0],
);
const labels = {
  model: "模型",
  support: "支撑",
  flush: "冲刷",
  tower: "擦料塔",
  other: "其他",
};
const base = computed(() => sum(Object.values(props.x.components)));
const days = computed(() => {
  const d = new Date(props.x.end * 1000);
  const cells = [];
  const max = Math.max(1, ...Object.values(props.x.days));
  for (let i = 0; i < 364 && d.getTime() >= props.x.start * 1000; i++) {
    const date = [
      d.getFullYear(),
      String(d.getMonth() + 1).padStart(2, "0"),
      String(d.getDate()).padStart(2, "0"),
    ].join("-");
    const n = props.x.days[date];
    cells.unshift({
      date,
      text: date + " · " + (n ? duration(n) : "无记录"),
      level: n ? Math.ceil((4 * n) / max) : 0,
    });
    d.setDate(d.getDate() - 1);
  }
  return cells;
});
const selected = ref("");
const stamp = (s: number) => new Date(s * 1000).toLocaleDateString("zh-CN");
</script>
<template>
  <div class="extra text-muted-foreground">
    <div class="production min-w-0">
      <h3>生产节奏</h3>
      <div class="cards grid grid-cols-2 gap-2">
        <div>
          平均每盘 · {{ x.timed }} 盘<b>{{ duration(x.average) }}</b>
        </div>
        <div>
          切片偏差 · {{ x.matched }} 盘<b>{{
            x.expected
              ? (x.actual > x.expected
                  ? "慢 "
                  : x.actual < x.expected
                    ? "快 "
                    : "持平 ") +
                pct(Math.abs(x.actual - x.expected), x.expected)
              : "未知"
          }}</b>
        </div>
        <div>
          单机最长连续<b>{{
            duration(Math.max(...x.ranks.map((r) => r.longest || 0), 0) || null)
          }}</b>
        </div>
        <div>
          最长多机并行<b>{{ duration(x.parallel) }}</b>
        </div>
      </div>
      <p v-if="x.matched">
        同批完成盘预计 {{ duration(x.expected) }}，记录
        {{
          duration(x.actual)
        }}。按首次观测至结束计算，含暂停，中途接入可能偏短。
      </p>
      <h3>
        打印热力图 <small>最长连续 {{ x.streak }} 天</small>
      </h3>
      <div class="scroll overflow-auto">
        <div class="heat" @mouseleave="selected = ''">
          <button
            v-for="(d, i) in days"
            :key="d.date"
            :style="
              i === 0
                ? { gridRowStart: ((new Date(d.date).getUTCDay() + 6) % 7) + 1 }
                : {}
            "
            :aria-label="d.text"
            :title="d.text"
            :data-level="d.level"
            @focus="selected = d.text"
            @click="selected = d.text"
            @mouseenter="selected = d.text"
          ></button>
        </div>
      </div>
      <p>
        {{
          selected ||
          (days[0]?.date ?? "") +
            " 至 " +
            (days[days.length - 1]?.date ?? "") +
            " · 每日机时越长颜色越深，灰色无记录"
        }}
      </p>
      <div class="notes grid grid-cols-2 gap-2">
        <span
          >夜班劳模 · 0–6 时<b>{{
            night?.night
              ? night.name + " · " + duration(night.night)
              : "暂无记录"
          }}</b></span
        >
        <span
          >全力开工 · {{ x.ranks.length }} 台同时运行<b>{{
            partial ? "记录不全" : duration(x.simultaneous)
          }}</b></span
        >
        <span
          >调色大师 · 单盘最多<b>{{
            x.colors ? x.colors + " 色" : "未知"
          }}</b></span
        >
        <span
          >爆款模型 · 同一切片同一盘<b>{{
            x.repeat ? x.repeat + " 次" : "未知"
          }}</b></span
        >
        <span
          >塑料里程碑 · {{ x.lengthCount }} / {{ finished }} 盘<b>{{
            x.meters == null ? "未知" : x.meters.toFixed(2) + " m"
          }}</b></span
        >
      </div>
      <h3>
        产能排行
        <button @click="site = !site">
          {{ site ? "按设备查看" : "按地点汇总" }}
        </button>
      </h3>
      <div class="scroll overflow-auto">
        <table>
          <thead>
            <tr>
              <th>{{ site ? "地点" : "设备" }}</th>
              <th>完成</th>
              <th>成功率</th>
              <th>机时</th>
              <th>耗材</th>
              <th v-if="!site">利用率</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(r, i) in rows" :key="i">
              <th>
                {{ r.name }}<small v-if="!site">{{ r.site }}</small>
              </th>
              <td data-label="完成">{{ r.finished }}/{{ r.count }}</td>
              <td data-label="成功率">{{ pct(r.finished, r.count) }}</td>
              <td data-label="机时">
                {{ duration(r.seconds)
                }}<small v-if="r.timed < r.count">{{ r.timed }} 盘</small>
              </td>
              <td data-label="耗材">
                {{ weight(r.grams)
                }}<small v-if="r.weighed < r.finished"
                  >{{ r.weighed }} 盘</small
                >
              </td>
              <td data-label="利用率" v-if="!site">
                {{ r.seconds ? pct(r.seconds, x.end - x.start) : "未知" }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p>
        成功率按完成盘占已结束任务的比例计算。利用率按
        {{ stamp(x.start) }}
        至今的自然时长计算，累计从首条有效记录开始。仅计已结束任务在窗口内的机时，含暂停，同机重叠合并。离线时间仍在分母内，缺测不补算。
      </p>
    </div>
    <div class="materials min-w-0">
      <h3>
        耗材利用率 <strong>{{ pct(x.components.model, base) }}</strong>
      </h3>
      <template v-if="base"
        ><div class="bar flex overflow-hidden mx-0 my-3">
          <i
            v-for="(label, k) in labels"
            :key="k"
            :style="{ flex: x.components[k] }"
          />
        </div>
        <div class="notes grid grid-cols-2 gap-2">
          <span v-for="(label, k) in labels" :key="k"
            >{{ label
            }}<b
              >{{ weight(x.components[k]) }} ·
              {{ pct(x.components[k], base) }}</b
            ></span
          >
        </div></template
      >
      <p>
        模型重量占可拆分总重，覆盖 {{ x.split }} /
        {{ finished }}
        盘。按路径特征估算，其他含未归类挤出。冲入模型的料计入模型。
      </p>
      <h3>
        彩虹税 <small>{{ x.multicolor }} 盘多色</small>
      </h3>
      <div class="cards grid grid-cols-2 gap-2">
        <div>
          额外耗材 · {{ x.tax.grams.count }} 盘<b>{{
            weight(x.tax.grams.value)
          }}</b>
        </div>
        <div>
          额外用时 · {{ x.tax.seconds.count }} 盘<b>{{
            duration(x.tax.seconds.value)
          }}</b>
        </div>
      </div>
      <p>
        仅估算多色盘中标记的独立冲刷与擦料塔，已含在总量内。未计固件换料等待，无法推算改成单色能节省多少。
      </p>
      <h3>
        材料构成
        <strong>{{
          x.cost == null ? "未计价" : "约 ¥" + x.cost.toFixed(2)
        }}</strong>
      </h3>
      <div class="notes grid grid-cols-2 gap-2">
        <span v-for="(g, k) in x.materials" :key="k"
          >{{ k }}<b>{{ weight(g) }} · {{ pct(g, total ?? 0) }}</b></span
        >
      </div>
      <p>
        已分类 {{ weight(sum(Object.values(x.materials))) }}，已计价
        {{ weight(x.priced) }}，已知总重
        {{ weight(total) }}。按工作室耗材库当前卷价估算，缺价或无法确认卷 ID
        的用量不计价。
      </p>
      <template v-if="x.supply">
        <p v-if="x.supply.inferredCost">
          含供料记录不完整时按切片用量和已识别料卷推断的成本，约 ¥{{
            x.supply.inferredCost.toFixed(2)
          }}。
        </p>
        <p v-if="x.supply.costLow != null && x.supply.costHigh != null">
          换卷位置有误差，已计价部分约 ¥{{ x.supply.costLow.toFixed(2) }} – ¥{{
            x.supply.costHigh.toFixed(2)
          }}。
        </p>
        <h3>供料追踪 <small>重量均为切片估算</small></h3>
        <div v-if="x.supply.tracked" class="notes grid grid-cols-2 gap-2">
          <span
            >已核实材料和颜色<b>{{ weight(x.supply.resolved) }}</b></span
          >
          <span
            >已识别具体卷<b>{{ weight(x.supply.tagged) }}</b></span
          >
        </div>
        <p v-if="x.supply.tracked">
          追踪 {{ x.supply.tracked }} 盘，已知总重
          {{ weight(x.supply.grams) }}。{{
            x.supply.splits
          }}
          盘按换卷位置分摊，{{ x.supply.unsplit }}
          盘有未能分摊的用量。
          <template v-if="x.supply.partial"
            >其中
            {{ x.supply.partial }}
            盘记录中断或中途接入，仅对可识别的用料推断成本。</template
          >
        </p>
        <p v-if="x.supply.legacy">
          历史
          {{ x.supply.legacy }}
          盘按切片登记，沿用原有卷关联，可能包含人工推断。<template
            v-if="x.supply.inferred"
            >已标记 {{ x.supply.inferred }} 条推断关联。</template
          >计价覆盖 {{ weight(x.supply.legacyPriced) }}。
        </p>
      </template>
    </div>
  </div>
</template>
<style scoped>
@media (min-width: 960px) {
  .extra {
    display: contents;
  }
  .production {
    grid-column: 2;
    grid-row: 1 / 3;
    border-left: 1px solid var(--border);
    padding-left: var(--pad);
  }
  .production > h3:first-child {
    border: 0;
    margin-top: 0;
    padding-top: 0;
  }
  .materials {
    grid-column: 1;
    grid-row: 2;
  }
}
.extra {
  font-size: 12px;
  line-height: 1.55;
}
h3,
.notes span {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
h3 {
  border-top: 1px solid var(--border);
  padding-top: 16px;
  margin: 18px 0 10px;
  color: var(--foreground);
  font-size: 15px;
}
small,
button,
strong {
  font-size: 12px;
  color: var(--brand, #447fe5);
}
.cards div {
  background: color-mix(in srgb, #5481f3 9%, transparent);
  border-radius: 10px;
  padding: 12px;
}
b {
  color: var(--foreground);
  overflow-wrap: anywhere;
}
.cards b {
  display: block;
  font-size: 16px;
  margin-top: 4px;
}
.notes {
  grid-template-columns: 1fr;
}
.heat {
  display: grid;
  grid-template-rows: repeat(7, 8px);
  grid-auto-flow: column;
  grid-auto-columns: 8px;
  gap: 2px;
  width: max-content;
}
.heat button {
  background: var(--border);
  border-radius: 2px;
  padding: 0;
  border: none;
  min-width: 0;
  min-height: 0;
  height: 8px;
  width: 8px;
}
.heat [data-level="1"] {
  background: #a6e6da;
}
.heat [data-level="2"] {
  background: #55c7b4;
}
.heat [data-level="3"] {
  background: #139b8d;
}
.heat [data-level="4"] {
  background: #006859;
}
table {
  width: 100%;
  text-align: right;
  border-collapse: collapse;
  white-space: nowrap;
}
th,
td {
  padding: 7px 4px;
  border-bottom: 1px solid var(--border);
}
th:first-child {
  text-align: left;
  white-space: normal;
  overflow-wrap: anywhere;
  min-width: 84px;
  color: var(--foreground);
}
small {
  display: block;
  font-weight: 400;
}
.bar {
  border-radius: 5px;
  height: 9px;
}
.bar i {
  border-radius: 0;
  height: 100%;
  width: auto;
  margin: 0;
  background: #447fe5;
}
.bar i:nth-child(2) {
  background: #27ac99;
}
.bar i:nth-child(3) {
  background: #ee9a34;
}
.bar i:nth-child(4) {
  background: #926bdd;
}
.bar i:last-child {
  background: #98a6bc;
}

small {
  background: transparent;
  padding: 0;
  color: var(--muted-foreground);
}
@media (max-width: 600px) {
  table,
  tbody {
    display: block;
  }
  thead {
    display: none;
  }
  tr {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 8px;
    border-bottom: 1px solid var(--border);
    padding: 10px 0;
  }
  th:first-child {
    grid-column: 1/-1;
  }
  th,
  td {
    white-space: normal;
    text-align: left;
    padding: 0;
    border: none;
  }
  td::before {
    content: attr(data-label);
    display: block;
    font-size: 11px;
    color: var(--muted-foreground);
  }
  td {
    color: var(--foreground);
  }
  th small {
    display: inline;
    margin-left: 6px;
  }
}
</style>
