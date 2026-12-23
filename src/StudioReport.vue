<script setup lang="ts">
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
  shallowRef,
  watch,
} from "vue";
import {
  ChartColumn,
  ChevronDown,
  ChevronRight,
  Clock3,
  Layers,
  Repeat2,
  RotateCw,
  X,
} from "@lucide/vue";
import { AccessChanged, readViews } from "./viewCache";
import { updatedAt } from "./studioHealth";
import HistoryLinks from "./HistoryLinks.vue";
import ReportInsights from "./ReportInsights.vue";
import type { Device } from "./devices";
import {
  boundaries,
  duration,
  parts,
  periods,
  weight,
  type Period,
  type StudioReport,
} from "./studioReport";

const props = defineProps<{
  devices: Device[];
  now: number;
  manage?: boolean;
}>();
const matching = ref(false);
const report = shallowRef<StudioReport>();
const period = ref<Period>("all");
const missing = ref(false);
const held = ref(false);
const observed = ref(0);
let reportUrl = "";
function runs(s: StudioReport["periods"][Period]) {
  return s.finished + s.cancelled + s.failed;
}
const stats = computed(() => {
  const selected = report.value?.periods[period.value];
  if (missing.value && selected && !runs(selected)) return undefined;
  return selected;
});
const fields = [
  { key: "grams", label: "耗材估算", format: weight },
  { key: "seconds", label: "用时估算", format: duration },
] as const;
const labels = ["flush", "tower"] as const;
const modal = ref<HTMLDialogElement>();
const folded = ref(false);
const failed = ref(false);
const range = computed(() => boundaries(props.now));
const total = computed(() => {
  const s = stats.value;
  return s ? runs(s) : 0;
});
const perHundred = computed(() => {
  const g = stats.value?.grams;
  if (!g?.covered || g.flush === null || g.tower === null || g.other === null)
    return null;
  // Exclude undivided plates from both sides of the ratio.
  const both = g.flush + g.tower;
  return both > 0 ? weight((100 * both) / (both + g.other)) : null;
});
const coverage = computed(() => {
  const s = stats.value;
  if (!s?.finished) return "";
  if (s.pending) return "正在分析 " + s.pending + " 盘";
  if (s.grams.covered === s.finished && s.seconds.covered === s.finished)
    return "";
  if (!s.grams.covered && !s.seconds.covered) return "暂无可拆分的切片明细";
  return (
    "已拆分耗材 " +
    s.grams.covered +
    " / " +
    s.finished +
    " 盘，用时 " +
    s.seconds.covered +
    " / " +
    s.finished +
    " 盘"
  );
});
const status = computed(() => {
  const r = report.value;
  if (failed.value && !r) return "暂时无法读取战报";
  if (!r) return "";
  if (missing.value && !stats.value) return "打印记录尚未载入";
  return [
    held.value ? updatedAt(observed.value) : "",
    r.sync?.missingReports ? "按已获取的记录统计" : "",
    r.incomplete ? "部分记录不完整" : "",
    stats.value && stats.value.recorded < total.value
      ? "部分任务缺少起止记录"
      : "",
    coverage.value,
  ]
    .filter(Boolean)
    .join(" · ");
});

let timer: number;
let controller: AbortController | undefined;
async function refresh(force: unknown = false) {
  window.clearTimeout(timer);
  controller?.abort();
  if (document.hidden) return;
  const { signal } = (controller = new AbortController());
  try {
    const url =
      "/api/v1/studio-report?" +
      range.value +
      "&offset=" +
      -new Date().getTimezoneOffset();
    for await (const view of readViews(
      url,
      signal,
      !report.value,
      force === true,
    )) {
      const data: StudioReport = view.data;
      if (data.sync?.denied) report.value = undefined;
      if (
        !data.hosts ||
        !Object.values(data.periods).every(
          (p) => p.seconds && p.grams && Array.isArray(p.palette?.top),
        ) ||
        !Object.keys(periods).every((p) => data.periods[p as Period])
      )
        throw Error();
      view.remember?.();
      // Different sources can produce the same host count. Keep a known
      // result for this exact range until its missing inputs have returned.
      missing.value = !!data.sync?.missingReports;
      if (
        missing.value &&
        report.value &&
        reportUrl === url &&
        runs(report.value.periods.all) &&
        (!report.value.sync?.missingReports ||
          runs(data.periods.all) < runs(report.value.periods.all))
      ) {
        held.value = true;
        continue;
      }
      if (
        !report.value &&
        !missing.value &&
        view.refreshing &&
        !data.periods.all.recorded &&
        !data.periods.all.finished
      )
        continue;
      if (view.memory) data.sync = { oldest: view.snapshot, refreshing: 1 };
      if (
        report.value &&
        reportUrl === url &&
        view.refreshing &&
        !view.snapshot &&
        !data.sync?.denied &&
        !data.sync?.snapshots &&
        data.hosts < report.value.hosts
      )
        continue;
      report.value = data;
      held.value = false;
      reportUrl = url;
      observed.value = data.sync?.oldest || view.snapshot || Date.now() / 1000;
      failed.value = false;
    }
  } catch (cause) {
    if (!signal.aborted) {
      if (cause instanceof AccessChanged) report.value = undefined;
      failed.value = true;
    }
  } finally {
    if (!signal.aborted)
      timer = window.setTimeout(
        refresh,
        missing.value || report.value?.periods.all.pending ? 12000 : 90000,
      );
  }
}
watch(
  [
    range,
    () =>
      JSON.stringify(
        props.devices
          .filter((d) => d.kind === "3d")
          .map((d) => [d.id, d.state, d.jobId, d.meshOnline]),
      ),
  ],
  refresh,
  { immediate: true },
);
onMounted(() => document.addEventListener("visibilitychange", refresh));
onBeforeUnmount(() => {
  window.clearTimeout(timer);
  controller?.abort();
  modal.value?.close();
  document.removeEventListener("visibilitychange", refresh);
});
</script>

<template>
  <Card
    as="section"
    size="panel"
    class="studio-report @container mb-gutter text-muted-foreground text-2xs tabular-nums"
    aria-label="工作室战报"
  >
    <div class="head gap-3 flex-wrap">
      <h3>
        <Button
          variant="soft"
          :aria-expanded="!folded"
          aria-controls="studio-metrics"
          @click="folded = !folded"
        >
          <ChartColumn />工作室战报<ChevronDown
            class="fold-icon w-3.5 text-muted-foreground"
          />
        </Button>
      </h3>
      <span class="count" v-if="stats">完成 {{ stats.finished }} 盘</span>
      <button
        v-if="stats?.palette.count"
        class="colors-preview"
        aria-haspopup="dialog"
        @click="modal?.showModal()"
      >
        <span aria-hidden="true"
          ><i
            v-for="color in stats.palette.top"
            :key="color.rgb"
            :style="{ backgroundColor: '#' + color.rgb }"
        /></span>
        {{ stats.palette.count }} 种颜色
      </button>
      <div
        v-if="stats || (report && runs(report.periods.all))"
        class="periods segments ml-auto"
        role="group"
        aria-label="战报时段"
      >
        <Button
          variant="segment"
          size="xs"
          class="h-7 gap-0 px-3"
          v-for="(name, key) in periods"
          :key="key"
          :aria-pressed="key === period"
          @click="period = key"
        >
          {{ name }}
        </Button>
      </div>
      <button
        v-if="stats"
        class="details-trigger"
        aria-label="战报明细"
        aria-haspopup="dialog"
        @click="modal?.showModal()"
      >
        <span>明细</span><ChevronRight />
      </button>
    </div>
    <div id="studio-metrics" v-show="!folded">
      <button
        v-if="stats && total"
        class="readings"
        aria-haspopup="dialog"
        @click="modal?.showModal()"
      >
        <span v-for="field in fields" :key="field.key" class="reading min-w-0">
          <span class="main-number"
            >{{ field.label
            }}<strong>{{ field.format(stats[field.key].total) }}</strong></span
          >
          <span
            class="meter flex overflow-hidden w-full gap-0.5 bg-background"
            aria-hidden="true"
          >
            <template v-for="(_, key) in parts" :key="key">
              <span
                v-if="stats[field.key][key]"
                :class="key"
                :style="{
                  flexGrow:
                    ((stats[field.key][key] ?? 0) * 100) /
                    (stats[field.key].total || 1),
                }"
              />
            </template>
          </span>
          <span class="split-legend flex-wrap">
            <span v-for="key in labels" :key="key">
              <i :class="key" />{{ parts[key] }}
              <b>{{ field.format(stats[field.key][key]) }}</b>
            </span>
          </span>
        </span>
        <span class="insights grid border-l border-l-border gap-1">
          <span
            ><Clock3 />累计机时<b>{{ duration(stats.elapsed) }}</b></span
          >
          <span v-if="stats.extra && stats.extra.streak > 1"
            ><Layers />连续开工<b>{{ stats.extra.streak }} 天</b></span
          >
          <span v-else-if="stats.parallel"
            ><Layers />多机并行<b>{{ duration(stats.parallel) }}</b></span
          >
          <span v-else-if="stats.longest"
            ><Layers />最长一盘<b>{{ duration(stats.longest) }}</b></span
          >
          <span v-if="stats.changes !== null"
            ><Repeat2 />预计换料<b>{{ stats.changes }} 次</b></span
          >
        </span>
      </button>
      <button
        v-if="stats?.extra && total && stats.finished"
        class="quick"
        aria-haspopup="dialog"
        @click="modal?.showModal()"
      >
        <span
          >平均每盘<b>{{ duration(stats.extra.average) }}</b
          ><small v-if="stats.extra.timed < stats.finished"
            >{{ stats.extra.timed }} 盘有记录</small
          ></span
        >
        <span
          >挤出长度<b>{{
            stats.extra.meters == null
              ? "未知"
              : stats.extra.meters.toFixed(1) + " m"
          }}</b
          ><small v-if="stats.extra.lengthCount < stats.finished"
            >{{ stats.extra.lengthCount }} 盘有记录</small
          ></span
        >
        <span
          >耗材成本<b>{{
            stats.extra.cost == null
              ? "未计价"
              : "约 ¥" + stats.extra.cost.toFixed(2)
          }}</b></span
        >
      </button>
      <div
        v-if="stats && !total && !status"
        class="notice gap-2 mt-2 flex-wrap"
      >
        这段时间还没有已结束的 3D 打印任务。
      </div>
      <div v-if="stats?.unlinked" class="notice gap-2 mt-2 flex-wrap">
        <button v-if="manage" aria-haspopup="dialog" @click="matching = true">
          {{ stats.unlinked }} 盘待关联切片<ChevronRight />
        </button>
        <span v-else>{{ stats.unlinked }} 盘待关联切片</span>
      </div>
      <div v-if="status" class="notice gap-2 mt-2 flex-wrap" role="status">
        {{ status }}
        <Button
          variant="link"
          size="inline"
          v-if="(failed && !report) || report?.incomplete"
          @click="refresh(true)"
        >
          <RotateCw />重试
        </Button>
      </div>
    </div>
    <HistoryLinks
      v-if="matching && manage"
      @close="
        matching = false;
        refresh();
      "
      @linked="refresh"
    />
    <dialog
      v-if="report && stats"
      ref="modal"
      class="report-dialog"
      :class="{ wide: stats.extra && total }"
      aria-label="战报明细"
      @click.self="modal?.close()"
    >
      <div class="sheet flex flex-col">
        <div class="heading border-b border-b-border gap-3">
          <h2>战报明细</h2>
          <span>{{ periods[period] }}</span>
          <Button
            variant="ghost"
            size="icon"
            class="icon"
            aria-label="关闭"
            autofocus
            @click="modal?.close()"
          >
            <X />
          </Button>
        </div>
        <div class="body overflow-auto">
          <div class="summary-block min-w-0">
            <div class="tally gap-2.5 flex-wrap">
              <b>完成 {{ stats.finished }} 盘</b>取消 {{ stats.cancelled }} 盘 ·
              失败 {{ stats.failed }} 盘
            </div>
            <div class="facts grid gap-3.5 bg-muted rounded-lg p-3.5 mt-3.5">
              <div>
                累计机时<b>{{ duration(stats.elapsed) }}</b>
              </div>
              <div>
                多机并行<b>{{ duration(stats.parallel) }}</b>
              </div>
              <div>
                最长一盘<b>{{ duration(stats.longest) }}</b>
              </div>
              <div>
                预计换料<b>{{
                  stats.changes === null ? "未知" : stats.changes + " 次"
                }}</b>
              </div>
            </div>
            <p v-if="total">
              按结束日统计，{{ stats.recorded }} /
              {{ total }}
              盘有起止记录。机时从首次上报到结束逐台累加，可能含预热和暂停。<template
                v-if="stats.occupied"
                >重叠时段只算一次，共工作
                {{ duration(stats.occupied) }}。</template
              ><template v-if="stats.cancelled + stats.failed"
                >取消和失败只计机时。</template
              >
            </p>
            <p v-else>所选时段没有已结束的 3D 打印任务。</p>
            <template v-if="stats.finished">
              <table>
                <thead>
                  <tr>
                    <th>已完成任务</th>
                    <th>耗材估算</th>
                    <th>用时估算</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="key in [
                      'flush',
                      'tower',
                      'other',
                      'unknown',
                    ] as const"
                    :key="key"
                    v-show="
                      key !== 'unknown' ||
                      stats.grams.unknown ||
                      stats.seconds.unknown
                    "
                  >
                    <th scope="row"><i :class="key" />{{ parts[key] }}</th>
                    <td>{{ weight(stats.grams[key], true) }}</td>
                    <td>{{ duration(stats.seconds[key]) }}</td>
                  </tr>
                </tbody>
                <tfoot>
                  <tr>
                    <th>已知合计</th>
                    <td>{{ weight(stats.grams.total, true) }}</td>
                    <td>{{ duration(stats.seconds.total) }}</td>
                  </tr>
                </tfoot>
              </table>
              <div class="coverage flex-wrap text-2xs">
                <span
                  v-if="
                    stats.grams.covered === stats.finished &&
                    stats.seconds.covered === stats.finished
                  "
                  >已拆分全部 {{ stats.finished }} 盘的耗材和用时</span
                >
                <span v-else v-for="field in fields" :key="field.key"
                  >{{ field.label }} {{ stats[field.key].known }} /
                  {{ stats.finished }} 盘，已拆分
                  {{ stats[field.key].covered }} 盘</span
                >
              </div>
              <p v-if="perHundred" class="ratio">
                按可拆分的切片估算，每 100 g 耗材中约有
                <b>{{ perHundred }}</b> 用于冲刷和擦料塔。
              </p>
              <div
                v-if="stats.palette.count"
                class="palette mx-0 my-3.5 px-0 py-3"
              >
                <h3>
                  用色排行 · 工作室代表色 {{ stats.palette.top[0]?.name }}
                  <span
                    >颜色完整 · {{ stats.palette.known }} /
                    {{ stats.finished }} 盘</span
                  >
                </h3>
                <ol>
                  <li v-for="c in stats.palette.top" :key="c.rgb">
                    <i :style="{ backgroundColor: '#' + c.rgb }" />{{ c.name
                    }}<b>{{ weight(c.grams) }}</b>
                  </li>
                </ol>
              </div>
              <details>
                <summary>如何计算耗材和用时</summary>
                <p>
                  总量取自切片。新任务按可核实的实际供料统计颜色，历史任务按切片登记。冲刷和擦料塔按标记内的挤出量与指令速度估算，不含换料等待。冲入模型或支撑的用料不单列为冲刷。总量已知但分项不可靠的部分列为“未拆分”。
                </p>
                <p>
                  换料次数覆盖 {{ stats.changeCoverage }} /
                  {{ stats.finished }} 盘。最长一盘仅计已完成任务。
                </p>
              </details>
            </template>
          </div>
          <ReportInsights
            v-if="stats.extra && total"
            :key="period"
            :x="stats.extra"
            :total="stats.grams.total"
            :finished="stats.finished"
            :partial="
              !!(
                report.offline ||
                report.unavailable ||
                report.incomplete ||
                report.sync?.snapshots ||
                report.sync?.refreshing
              )
            "
          />
          <div class="source border-t border-t-border mt-3.5 pt-3 text-2xs">
            {{ report.offline || report.unavailable || failed || report.sync?.snapshots ? "按已获取的记录统计" : "按任务记录统计" }}<span v-if="stats.duplicates">
              · 合并 {{ stats.duplicates }} 条重复上报</span
            >
            <span v-if="report.hosts > 1 && stats.unverified">
              · {{ stats.unverified }} 盘缺少设备标识，可能包含重复记录</span
            >
            <div v-if="status">{{ status }}</div>
          </div>
        </div>
      </div>
    </dialog>
  </Card>
</template>

<style scoped>
.studio-report {
  --rest: #507ae1;
  --flush: #ec9541;
  --tower: #14ac92;
  padding: 13px clamp(16px, 1.55vw, 24px);
}
.dark .studio-report {
  --rest: #729afb;
  --flush: #f8b564;
  --tower: #46ceae;
}
.head,
h3 button,
.periods,
.details-trigger,
.main-number,
.split-legend,
.split-legend > span,
.insights > span,
.notice,
.notice button,
.heading,
.tally,
.coverage {
  display: flex;
  align-items: center;
}
h3 button {
  gap: 8px;
  color: var(--foreground);
  font-size: 15px;
}
h3 svg:first-child,
.details-trigger,
.notice button {
  color: var(--accent-foreground);
}
h3 button[aria-expanded="false"] .fold-icon {
  transform: rotate(-90deg);
}
.details-trigger {
  gap: 1px;
  font-weight: 580;
  min-height: 32px;
}
.details-trigger:hover,
.notice button:hover {
  text-decoration: underline;
}
.details-trigger svg,
.notice svg {
  width: 16px;
}
.colors-preview,
.colors-preview > span,
.palette ol,
.palette li,
.palette h3 {
  display: flex;
  align-items: center;
}
.colors-preview {
  gap: 6px;
  min-height: 32px;
}
.colors-preview > span {
  padding-left: 4px;
}
.colors-preview i,
.palette i {
  width: 15px;
  height: 15px;
  border-radius: 50%;
  box-shadow:
    inset 0 0 0 1px #60728a3d,
    0 0 0 1.5px var(--card);
}
.colors-preview i {
  margin-left: -4px;
}
.palette {
  border-block: 1px solid var(--hairline);
}
.palette h3 {
  color: var(--foreground);
  font-size: 14px;
  gap: 10px;
  flex-wrap: wrap;
}
.palette h3 span {
  color: var(--muted-foreground);
  font-size: 12px;
  font-weight: 400;
}
.palette ol {
  gap: 12px;
  list-style: none;
  margin: 10px 0 0;
  padding: 0;
  flex-wrap: wrap;
  justify-content: space-between;
}
.palette li {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 3px 6px;
  font-size: 12px;
}
.palette b {
  grid-column: 2;
  color: var(--foreground);
}
.readings {
  width: 100%;
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(195px, 0.7fr);
  gap: clamp(16px, 3cqw, 32px);
  margin: 10px 0 2px;
  border-radius: 5px;
}
.quick {
  display: grid;
  width: 100%;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  border-top: 1px solid var(--border);
  padding: 11px 0 0;
  margin-top: 13px;
  text-align: left;
  gap: 10px 16px;
  color: var(--muted-foreground);
  font-size: 12px;
}
.quick span {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 3px 7px;
  overflow-wrap: anywhere;
}
.quick b {
  font-size: 14px;
  color: var(--foreground);
  font-weight: 650;
}
.quick small {
  font-size: 11px;
}
.quick:hover b {
  color: var(--rest);
}
@container (max-width: 560px) {
  .quick {
    column-gap: 6px;
    grid-template-columns: 1.2fr 1fr 1fr;
  }
  .quick b {
    font-size: clamp(11px, 3.65cqi, 14px);
  }
  .quick span {
    flex-direction: column;
  }
}
.main-number {
  gap: 6px;
  justify-content: space-between;
  flex-wrap: wrap;
}
strong,
.reading b,
.insights b,
.facts b,
.tally b,
td {
  color: var(--foreground);
}
strong {
  margin: 0;
  white-space: normal;
  max-width: 100%;
  overflow-wrap: anywhere;
  font-size: 20px;
  font-weight: 670;
  letter-spacing: -0.025em;
  line-height: 1.25;
}
.meter {
  height: 7px;
  border-radius: 5px;
  margin: 9px 0 8px;
}
.meter > span {
  flex-basis: 0;
}
.flush {
  background: var(--flush);
}
.tower {
  background: var(--tower);
}
.other {
  background: var(--rest);
}
.unknown {
  background: repeating-linear-gradient(
    120deg,
    var(--input) 0 3px,
    var(--border) 3px 6px
  );
}
.split-legend {
  gap: 3px 14px;
}
.split-legend > span {
  gap: 5px;
  white-space: nowrap;
}
.split-legend b,
.insights b {
  font-weight: 590;
}
i {
  width: 8px;
  height: 8px;
  border-radius: 3px;
  flex: none;
}
.insights {
  align-content: space-between;
  padding-left: clamp(16px, 2.5cqw, 28px);
}
.insights > span {
  gap: 6px;
  flex-wrap: wrap;
}
.insights b {
  margin-left: auto;
}
.insights svg {
  width: 15px;
  height: 15px;
  color: var(--accent-foreground);
}
.notice button {
  gap: 4px;
}
.report-dialog {
  width: min(590px, calc(100vw - 24px));
  color: var(--muted-foreground);
  background: var(--card);
  padding: 0;
  max-height: none;
  border-radius: 20px;
  border: 1px solid var(--border);
  font-size: 13px;
  box-shadow: 0 16px 60px #081b4233;
}
@media (min-width: 960px) {
  .report-dialog.wide {
    width: min(1180px, 96vw);
  }
  .wide .body {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    grid-template-rows: auto 1fr auto;
    column-gap: var(--pad);
  }
  .wide .source {
    grid-column: 1 / -1;
  }
}
.report-dialog::backdrop {
  background: #09142a66;
  backdrop-filter: blur(4px);
}
.sheet {
  --pad: clamp(16px, 4vw, 24px);
  max-height: calc(100dvh - 32px);
}
.heading {
  padding: 14px var(--pad);
}
h2 {
  font-size: 19px;
  color: var(--foreground);
  margin: 0;
}
.icon {
  margin-left: auto;
  background: var(--background);
}
.body {
  padding: 18px var(--pad);
}
.tally b {
  font-size: 15px;
}
.facts {
  grid-template-columns: repeat(4, 1fr);
}
.facts b {
  display: block;
  font-size: 15px;
  margin-top: 3px;
}
p {
  margin: 12px 0;
  line-height: 1.7;
}
table {
  width: 100%;
  border-collapse: collapse;
  margin: 18px 0 10px;
  text-align: right;
}
th:first-child {
  text-align: left;
}
th,
td {
  padding: 8px 0;
  border-bottom: 1px solid var(--hairline);
  font-weight: 500;
}
tfoot td,
tfoot th {
  font-weight: 660;
  background: var(--muted);
}
th:first-child {
  padding-left: 8px;
}
th:last-child,
td:last-child {
  padding-right: 8px;
}
th i {
  margin-right: 7px;
}
.ratio {
  margin: 7px 0 0;
}
.ratio b {
  color: var(--accent-foreground);
  white-space: nowrap;
}
.coverage {
  gap: 3px 16px;
}
details {
  margin-top: 14px;
}
summary {
  color: var(--accent-foreground);
  cursor: pointer;
}
@container (max-width: 760px) {
  .colors-preview {
    display: none;
  }
  .readings {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px 22px;
  }
  .insights {
    grid-column: 1/-1;
    display: flex;
    gap: 8px 18px;
    flex-wrap: wrap;
    border: 0;
    border-top: 1px solid var(--hairline);
    padding: 9px 0 0;
  }
}
@container (max-width: 550px) {
  .head {
    gap: 5px;
  }
  .count,
  .details-trigger span,
  .insights span:nth-child(2) {
    display: none;
  }
  .details-trigger {
    width: 26px;
    justify-content: center;
  }
  h3 button {
    gap: 4px;
    font-size: 14px;
  }
  .periods button {
    padding-inline: 8px;
  }
  .main-number {
    align-items: flex-start;
    flex-direction: column;
    gap: 2px;
  }
  strong {
    font-size: 17px;
  }
  .split-legend {
    display: grid;
    gap: 4px;
    font-size: 11px;
  }
  .split-legend b {
    margin-left: auto;
  }
  .insights {
    justify-content: space-between;
  }
  .insights > span {
    gap: 4px;
  }
  .readings {
    gap: 10px 16px;
  }
}
@container (max-width: 320px) {
  strong {
    font-size: clamp(14px, 5.4cqw, 17px);
  }
  .fold-icon {
    display: none;
  }
  .periods button {
    padding-inline: 5px;
  }
  .split-legend > span {
    white-space: normal;
    gap: 3px;
  }
  .readings {
    column-gap: 10px;
  }
  .insights svg {
    display: none;
  }
  .split-legend b {
    text-align: right;
  }
}
@container (max-width: 245px) {
  .head {
    flex-wrap: wrap;
  }
  .head h3 {
    width: 100%;
  }
  .periods {
    margin-left: 0;
  }
}
@media (max-width: 550px) {
  .facts {
    grid-template-columns: repeat(2, 1fr);
  }
  .body {
    font-size: 12px;
  }
  .palette ol {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .palette li {
    font-size: 11px;
    display: flex;
    flex-wrap: wrap;
  }
  .palette b {
    margin-left: auto;
  }
}
</style>
