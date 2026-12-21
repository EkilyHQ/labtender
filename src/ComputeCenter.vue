<script setup lang="ts">
import SyncBadge from "./SyncBadge.vue";
import { Input } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/checkbox";
import { Button } from "@/components/ui/button";
import { readModel, syncText } from "./viewCache";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import {
  Activity,
  ChartNoAxesCombined,
  CheckCheck,
  ChevronRight,
  CircleCheck,
  Clock3,
  Cpu,
  Layers3,
  LoaderCircle,
  ScanEye,
  BrainCircuit,
  SlidersHorizontal,
} from "@lucide/vue";
import { transportName, type Transport } from "./topology";

const emit = defineEmits<{ host: [id: string] }>();
const kinds = {
  slice: "3MF 切片",
  "filament-analysis": "耗材分析",
  "bed-train": "清床模型训练",
  "bed-infer": "清床模型验证",
};
const icons = {
  slice: Layers3,
  "filament-analysis": ChartNoAxesCombined,
  "bed-train": BrainCircuit,
  "bed-infer": ScanEye,
};
type Kind = keyof typeof kinds;
const phases: Record<string, string> = {
  sending: "传输文件",
  checking: "检查输入",
  slicing: "切片中",
  analyzing: "分析中",
  training: "训练中",
  inferring: "验证中",
  validating: "验证中",
  verifying: "核对文件",
  retrieving: "取回结果",
  reconnecting: "重新连接",
  retrying: "等待重试",
  waiting: "等待主机",
};
type Task = {
  capability: Kind;
  running: boolean;
  phase: string;
  waiting: number;
  progress: number;
  worker: string;
  count: number;
  reasons: string[];
  minimum: number | null;
  relaxIn: number | null;
  nextMinimum: number | null;
  retryIn: number | null;
  estimate: {
    queue: number;
    compute: number;
    upload: number;
    download: number;
    total: number;
    samples: number;
  } | null;
};
type Summary = {
  measuredAt?: number | null;
  measuring?: boolean;
  measureBlock?: string;
  scores: { single: number; multi: number; ai: number } | null;
  available: number | null;
  cpu: number | null;
  memory: number | null;
  capabilities: Kind[];
  localOnly: boolean;
  current: Kind | null;
  reason: string;
  today: number;
  reused: number;
  warning: boolean;
  tasks: Task[];
};
const states = {
  online: "在线",
  refreshing: "正在同步",
  offline: "离线",
  indirect: "请升级发起主机以使用中转计算",
  unsupported: "尚未报告计算能力",
  unavailable: "暂时无法读取",
};
type Host = {
  node: string;
  name: string;
  transport: "local" | Transport;
  path?: string[];
  via?: string | null;
  status: keyof typeof states;
  summary?: Summary;
};
type Limits = {
  maxCpu: number;
  minMemory: number;
  minDisk: number;
  offload: boolean;
};
type Model = { hosts: Host[]; limits: Limits; editable: boolean };
const snapshotAt = ref(0);
const data = ref<Model>(),
  draft = ref<Limits>(),
  saving = ref(false),
  status = ref(""),
  error = ref(false);
const hosts = computed(() => data.value?.hosts || []);
const syncing = computed(() =>
  hosts.value.filter((h) => h.status === "refreshing"),
);
function connection(h: Host) {
  if (h.transport === "local") return "本机";
  if (h.status === "offline") return "未连接";
  const via = h.path && h.path.length > 2 ? h.path.slice(1, -1) : h.via ? [h.via] : [];
  if (via.length) {
    const names = via.map(id => hosts.value.find(row => row.node === id)?.name || id.slice(0, 8));
    return "经 " + names.join(" → ") + " 中转";
  }
  if (h.status === "indirect") return "中转连接";
  return transportName(h.transport);
}
const active = computed(() =>
  hosts.value.flatMap((h) => (h.summary ? [h.summary] : [])),
);
const tasks = computed(() =>
  hosts.value
    .flatMap(
      (h) =>
        h.summary?.tasks.map((t) => ({ ...t, node: h.node, origin: h.name })) ||
        [],
    )
    .sort(
      (a, b) => Number(b.running) - Number(a.running) || b.waiting - a.waiting,
    ),
);
const capacity = computed(() =>
  active.value.some((s) => s.available != null)
    ? active.value.reduce((n, s) => n + (s.available || 0), 0).toLocaleString()
    : "—",
);
const amount = (running: boolean) =>
  tasks.value
    .filter((t) => t.running === running)
    .reduce((n, t) => n + t.count, 0);
const totals = computed(() => [
  { name: "可用算力", value: capacity.value, icon: Cpu },
  { name: "执行中", value: amount(true), icon: Activity },
  { name: "等待中", value: amount(false), icon: Clock3 },
  {
    name: "今日完成",
    value: active.value.reduce((n, s) => n + s.today, 0),
    icon: CircleCheck,
  },
]);
const duration = (s: number) =>
  s < 60
    ? Math.ceil(s) + " 秒"
    : s < 3600
      ? Math.floor(s / 60) + " 分钟"
      : Math.floor(s / 3600) + " 小时 " + Math.floor((s % 3600) / 60) + " 分钟";
const memory = (n: number) =>
  n >= 1024 ? (n / 1024).toFixed(1) + " GiB" : n + " MiB";
const ability = (s: Summary) =>
  s.capabilities
    .map((k) =>
      k === "filament-analysis" && s.localOnly ? "本机分析" : kinds[k],
    )
    .join(" · ");
let timer: number | undefined,
  reading = false,
  generation = 0;
const lifetime = new AbortController();
const signal = () =>
  AbortSignal.any([lifetime.signal, AbortSignal.timeout(12000)]);
async function load() {
  if (document.hidden || reading || saving.value || lifetime.signal.aborted)
    return;
  reading = true;
  const version = generation;
  const model = readModel("/manage/compute/center");
  if (!data.value) {
    const saved = model.previous();
    if (saved) {
      data.value = saved.data;
      snapshotAt.value = saved.at;
    }
  }
  try {
    const res = await fetch("/manage/compute/center", {
      cache: "no-store",
      headers: { "X-Lab-View": "first" },
      signal: signal(),
    });
    if ([401, 403].includes(res.status)) {
      model.forget();
      data.value = undefined;
      draft.value = undefined;
    }
    if (!res.ok) throw Error();
    const next = await res.json();
    if (!Array.isArray(next.hosts) || !next.hosts[0]?.summary) throw Error();
    if (version === generation && model.current() && !lifetime.signal.aborted) {
      if (!next.hosts.some((h: Host) => h.status === "refreshing"))
        model.remember({ hosts: next.hosts, editable: false });
      snapshotAt.value = 0;
      data.value = next;
      error.value = false;
    }
  } catch {
    if (version === generation) error.value = true;
  } finally {
    reading = false;
    if (!lifetime.signal.aborted && !document.hidden)
      timer = window.setTimeout(
        refresh,
        !error.value && syncing.value.length ? 1000 : 5000,
      );
  }
}
function refresh() {
  clearTimeout(timer);
  void load();
}
onMounted(() => {
  document.addEventListener("visibilitychange", refresh);
  window.addEventListener("online", refresh);
  refresh();
});
onBeforeUnmount(() => {
  lifetime.abort();
  clearTimeout(timer);
  document.removeEventListener("visibilitychange", refresh);
  window.removeEventListener("online", refresh);
});
const pending = ref(new Set<string>());
const notices = ref<Record<string, string>>({});
function disabled(h: Host) {
  return (
    !h.summary ||
    h.status !== "online" ||
    h.summary.measuredAt == null ||
    !!h.summary.measureBlock ||
    !!h.summary.measuring ||
    pending.value.has(h.node) ||
    !!snapshotAt.value ||
    error.value
  );
}
async function measure(h: Host) {
  if (disabled(h)) return;
  pending.value.add(h.node);
  notices.value[h.node] = "";
  try {
    const res = await fetch("/manage/compute/measure", {
      method: "POST",
      headers: { "X-Labtender": "manage", "Content-Type": "application/json" },
      body: JSON.stringify({ node: h.node }),
      signal: signal(),
    });
    const result = await res.json();
    if (!res.ok || !result.ok)
      notices.value[h.node] =
        res.status === 409
          ? result.detail
          : "未确认测量结果，请核对上次测量时间";
    else readModel("/manage/compute/center").forget();
  } catch {
    notices.value[h.node] = "未确认测量结果，请核对上次测量时间";
  } finally {
    pending.value.delete(h.node);
    refresh();
  }
}
async function save() {
  if (
    !data.value?.editable ||
    error.value ||
    snapshotAt.value ||
    saving.value ||
    !draft.value
  )
    return;
  generation++;
  saving.value = true;
  status.value = "";
  try {
    const res = await fetch("/manage/compute/limits", {
      method: "POST",
      headers: { "X-Labtender": "manage", "Content-Type": "application/json" },
      body: JSON.stringify(draft.value),
      signal: signal(),
    });
    if (!res.ok) {
      status.value =
        res.status === 409
          ? "本机任务结束后再修改计算设置。"
          : "未保存，请核对数值和权限。";
      return;
    }
    data.value.limits = await res.json();
    readModel("/manage/compute/center").forget();
    draft.value = undefined;
    status.value = "已保存本机限制";
  } catch {
    status.value = "未能确认保存结果，请刷新后核对。";
  } finally {
    saving.value = false;
    refresh();
  }
}
</script>
<template>
  <div
    class="center px-6 py-5 text-foreground text-sm wrap-anywhere"
    aria-label="工作室计算中心"
  >
    <div class="head flex-wrap gap-x-3 gap-y-1.5">
      <h3>工作室计算中心</h3>
      <SyncBadge scope="计算中心" :note="!error ? syncText({ oldest: snapshotAt, refreshing: snapshotAt || syncing.length }) : ''" />
      <span v-if="data" class="muted"
        >{{ active.length }} / {{ hosts.length }} 台主机已上报</span
      >
      <button
        v-if="data?.editable"
        class="settings"
        :disabled="saving || error"
        :aria-expanded="!!draft"
        @click="
          draft = draft ? undefined : { ...data.limits };
          status = '';
        "
      >
        <SlidersHorizontal />本机限制
      </button>
    </div>
    <form v-if="draft" @submit.prevent="save">
      <div class="fields grid grid-cols-3 gap-3 mb-3">
        <label
          >CPU 负载上限 (%)<Input
            required
            type="number"
            min="5"
            max="100"
            v-model.number="draft.maxCpu"
        /></label>
        <label
          >最低可用内存 (MiB)<Input
            required
            type="number"
            min="64"
            max="16777216"
            v-model.number="draft.minMemory"
        /></label>
        <label
          >最低剩余磁盘 (MiB)<Input
            required
            type="number"
            min="8"
            max="1073741824"
            v-model.number="draft.minDisk"
        /></label>
      </div>
      <label class="along"
        ><Checkbox
          v-model="draft.offload"
        />允许将本机归档切片交给配对主机分析</label
      >
      <p>
        接收其他主机的任务需在主机详情启用插件。插件和本机限制中更严格的条件始终有效。清床训练至少需要
        4 GiB 可用内存和工作站级主机。
      </p>
      <Button type="submit" class="save" :disabled="saving || error">
        {{ saving ? "保存中" : "保存限制" }}
      </Button>
    </form>
    <p v-if="status" role="status">{{ status }}</p>
    <p role="alert" v-if="error">
      无法读取计算状态{{ data ? "，下方为上次结果" : "" }}。<Button
        variant="link"
        size="inline"
        class="link"
        @click="refresh"
      >
        重试
      </Button>
    </p>
    <p v-else-if="!data" class="along" role="status">
      <LoaderCircle />正在读取工作室计算状态…
    </p>
    <template v-if="data">
      <div class="metrics grid grid-cols-4 bg-muted border border-hairline">
        <div v-for="m in totals" :key="m.name">
          <span class="along"><component :is="m.icon" />{{ m.name }}</span>
          <strong>{{ m.value }}</strong>
        </div>
      </div>
      <div
        class="host headings grid items-center gap-5 border-b border-b-hairline text-2xs px-1.5 py-2.5 text-muted-foreground"
        aria-hidden="true"
      >
        <span>计算主机</span><span>可用算力</span><span>主机负载</span
        ><span>当前状态</span>
      </div>
      <div
        class="host grid items-center gap-5 border-b border-b-hairline"
        v-for="h in hosts"
        :key="h.node"
      >
        <div>
          <Button
            variant="link"
            size="inline"
            type="button"
            class="link along"
            @click="emit('host', h.node)"
          >
            {{ h.name }}<ChevronRight />
          </Button>
          <small class="block whitespace-normal wrap-anywhere">{{ connection(h) }}</small>
        </div>
        <template v-if="h.summary">
          <div>
            <div class="along" v-if="h.summary.available != null">
              <div
                class="meter h-2 overflow-hidden flex-1 bg-border"
                aria-hidden="true"
              >
                <i :style="{ width: h.summary.available / 10 + '%' }" />
              </div>
              <b>{{ h.summary.available }}</b>
            </div>
            <small v-if="h.summary.scores"
              >单核 {{ h.summary.scores.single }} · 多核
              {{ h.summary.scores.multi }} · AI {{ h.summary.scores.ai }}</small
            >
            <small v-else>尚未测量</small>
            <template v-if="h.summary.measuredAt != null">
              <small v-if="h.summary.measuredAt"
                >上次测量
                {{
                  new Date(h.summary.measuredAt * 1000).toLocaleString(
                    "zh-CN",
                    {
                      month: "numeric",
                      day: "numeric",
                      hour: "2-digit",
                      minute: "2-digit",
                      second: "2-digit",
                      hour12: false,
                    },
                  )
                }}</small
              >
              <Button
                variant="soft"
                class="measure"
                type="button"
                :aria-label="h.name + ' 立即测量'"
                :disabled="disabled(h)"
                @click="measure(h)"
              >
                <LoaderCircle
                  v-if="pending.has(h.node) || h.summary.measuring"
                  class="spin"
                /><Activity v-else />
                {{
                  pending.has(h.node) || h.summary.measuring
                    ? "测量中…"
                    : "立即测量"
                }}
              </Button>
              <small
                role="status"
                v-if="
                  !snapshotAt &&
                  !error &&
                  !h.summary.measuring &&
                  !pending.has(h.node)
                "
                >{{ h.summary.measureBlock || notices[h.node] }}</small
              >
            </template>
            <small v-else-if="h.transport !== 'local'">更新主机后可测量</small>
          </div>
          <div class="load">
            CPU {{ h.summary.cpu == null ? "—" : h.summary.cpu + "%" }}
            <small>{{
              h.summary.memory == null
                ? "内存未知"
                : "可用 " + memory(h.summary.memory)
            }}</small>
          </div>
          <div>
            <div
              class="along line text-xs"
              :class="{
                free: !h.summary.current && !h.summary.reason,
                busy: h.summary.current,
              }"
            >
              {{
                h.summary.current
                  ? kinds[h.summary.current]
                  : h.summary.reason || "空闲"
              }}
            </div>
            <small>{{ ability(h.summary) }}</small>
            <small class="problem" v-if="h.summary.warning"
              >计算记录或配置不可用</small
            >
          </div>
        </template>
        <div v-else class="absent text-muted-foreground">—</div>
        <span v-if="!h.summary" class="along line text-xs">
          <LoaderCircle v-if="h.status === 'refreshing'" class="animate-spin" />
          {{ states[h.status] }}
        </span>
      </div>
      <div class="head jobs flex-wrap gap-x-3 gap-y-1.5 justify-between">
        <h3>任务动态</h3>
        <small
          >本次已复用
          {{ active.reduce((n, s) => n + s.reused, 0) }} 份分析结果</small
        >
      </div>
      <div
        class="empty along bg-muted rounded-md px-4 py-3.5 text-muted-foreground text-xs"
        v-if="!tasks.length"
      >
        <CheckCheck />已上报的主机暂无计算任务
      </div>
      <div
        class="job bg-muted rounded-md px-4 py-3.5"
        v-for="(t, i) in tasks"
        :key="t.node + i"
      >
        <span
          class="job-icon grid place-items-center w-8 h-8 rounded-sm"
          :class="{ waiting: !t.running }"
          ><component :is="icons[t.capability]"
        /></span>
        <div>
          <div class="head flex-wrap gap-x-3 gap-y-1.5">
            <b
              >{{ kinds[t.capability]
              }}<template v-if="t.count > 1"> · {{ t.count }} 盘</template></b
            >
            <span class="muted"
              >{{ t.origin
              }}<template v-if="t.worker && t.worker !== t.origin">
                → {{ t.worker }}</template
              ></span
            >
            <span
              class="state ml-auto text-xs font-semibold"
              :class="{ pending: !t.running }"
              >{{ phases[t.phase] || t.phase
              }}{{
                t.running
                  ? t.progress
                    ? " · " + t.progress + "%"
                    : ""
                  : " · 已等 " + duration(t.waiting)
              }}</span
            >
          </div>
          <progress
            v-if="t.running"
            max="100"
            :value="t.progress || undefined"
            :aria-label="kinds[t.capability] + '进度'"
          />
          <small v-if="t.estimate"
            >派发时预计共 {{ duration(t.estimate.total) }}，含排队
            {{ duration(t.estimate.queue) }}、传输
            {{ duration(t.estimate.upload + t.estimate.download) }}、计算
            {{ duration(t.estimate.compute) }} ·
            {{
              t.estimate.samples
                ? "参考 " + t.estimate.samples + " 次执行"
                : "初始估计"
            }}</small
          >
          <p v-if="t.reasons.length">{{ t.reasons.join("，") }}</p>
          <small v-if="t.relaxIn != null || t.minimum || t.retryIn">
            <template v-if="t.minimum"
              >当前优先 {{ t.minimum }} 分以上</template
            >
            <template v-if="t.relaxIn != null">
              · {{ duration(t.relaxIn) }}后{{
                t.nextMinimum
                  ? "降至 " + t.nextMinimum + " 分"
                  : "允许低性能主机参与"
              }}</template
            >
            <template v-if="t.retryIn">
              {{ duration(t.retryIn) }}后重试</template
            >
          </small>
        </div>
      </div>
      <details>
        <summary>算力和任务如何统计</summary>
        <p>
          算力采用本机短测，单核、多核和 AI（处理清床特征的 CPU 运算）各 1,000
          分为上限。平均分按当前空闲 CPU
          比例折算。忙碌或没有可共享插件时，可用算力为
          0。未测量的主机不计入算力合计。
        </p>
        <p>
          任务由发起主机统计，按各自当地日期计入今日完成。页面只汇总已上报的主机。调度会考虑任务类型、数据位置、传输速度和以往用时。小切片可以优先在本机处理，等待只放宽性能偏好。
        </p>
      </details>
    </template>
  </div>
</template>
<style scoped>
.head,
.along {
  display: flex;
  align-items: center;
  gap: 6px;
}
h3 {
  font-size: 17px;
}
small,
p,
details {
  font-size: 12px;
  line-height: 1.6;
  color: var(--muted-foreground);
}
small {
  display: block;
  background: transparent;
  font-weight: 400;
  padding: 0;
  margin-top: 2px;
}
p {
  margin: 6px 0;
}
.settings,
.save {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border-radius: 8px;
  padding: 7px 12px;
  font-weight: 580;
  font-size: 13px;
}
.settings,
.job-icon {
  margin-left: auto;
  color: var(--accent-foreground);
  background: var(--accent);
}
.settings svg,
.link svg,
.metrics svg {
  width: 16px;
  height: 16px;
}
.save {
  background: var(--primary);
  color: var(--primary-foreground);
}
form {
  padding: 16px;
  border-radius: 12px;
  background: var(--muted);
  margin: 14px 0;
  font-size: 13px;
}
input[type="number"] {
  width: 100%;
  margin-top: 5px;
  border: 1px solid var(--input);
  background: var(--card);
  padding: 7px 10px;
  border-radius: 8px;
}
input[type="checkbox"] {
  margin: 0;
  width: 16px;
  height: 16px;
}
[role="alert"],
.problem {
  color: var(--warning);
}
.metrics {
  padding: 17px 0;
  border-radius: 13px;
  margin: 18px 0 10px;
}
.metrics div {
  padding: 0 22px;
}
.metrics div + div {
  border-left: 1px solid var(--border);
}
.metrics span {
  font-size: 13px;
  color: var(--muted-foreground);
}
.metrics svg,
.metrics div:first-child strong,
.state {
  color: var(--accent-foreground);
}
.metrics div:nth-child(2) svg,
.free {
  color: var(--success);
}
.metrics div:nth-child(3) svg,
.pending {
  color: var(--warning);
}
.metrics div:nth-child(4) svg {
  color: var(--queue-ink);
}
.metrics strong {
  font-size: 26px;
  font-weight: 650;
  display: block;
  margin-top: 3px;
  line-height: 1.25;
}
.host {
  grid-template-columns:
    minmax(0, 1fr) minmax(0, 1.45fr) minmax(0, 0.76fr)
    minmax(0, 1.4fr);
  padding: 13px 6px;
}
.link {
  font-weight: 600;
  color: var(--foreground);
  text-align: left;
  gap: 2px;
}
.link svg,
.link:hover,
.line.busy {
  color: var(--accent-foreground);
}
.meter {
  border-radius: 3px;
  mask: repeating-linear-gradient(
    to right,
    #000 0 calc(5% - 2px),
    transparent calc(5% - 2px) 5%
  );
}
.meter i {
  display: block;
  border-radius: 0;
  background: var(--accent-foreground);
  height: 100%;
}
.meter + b {
  text-align: right;
  min-width: 3ch;
}
.line:before {
  content: "";
  width: 7px;
  height: 7px;
  background: currentColor;
  border-radius: 100%;
  flex: none;
  opacity: 0.65;
}
.absent {
  grid-column: span 2;
}
.jobs {
  margin: 24px 0 12px;
}
.job,
.empty {
  margin-top: 9px;
}
.job {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 12px;
}
.job-icon.waiting {
  background: var(--warning-soft);
  color: var(--warning);
}
.job p {
  color: var(--foreground);
  font-size: 13px;
}
progress {
  display: block;
  width: 100%;
  height: 7px;
  margin: 7px 0;
  accent-color: var(--accent-foreground);
}
progress[value] {
  appearance: none;
  border: 0;
  background: var(--border);
  border-radius: 4px;
  overflow: hidden;
}
progress[value]::-webkit-progress-bar {
  background: var(--border);
}
progress[value]::-webkit-progress-value {
  background: var(--accent-foreground);
  border-radius: 4px;
}
progress[value]::-moz-progress-bar {
  background: var(--accent-foreground);
  border-radius: 4px;
}
details {
  margin-top: 16px;
}
.measure {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-top: 6px;
  padding: 5px 9px;
  border-radius: 8px;
  font-size: 12px;
  font-weight: 600;
  color: var(--primary-foreground);
  background: var(--primary);
}
.measure svg {
  width: 14px;
  height: 14px;
}
.measure:disabled {
  opacity: 0.65;
  cursor: default;
}
summary {
  cursor: pointer;
  width: fit-content;
}
@container (max-width:680px) {
  .center {
    padding: 16px;
  }
  .metrics div {
    padding: 0 10px;
  }
  .host {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.25fr);
    gap: 6px 12px;
    padding: 12px 0;
  }
  .headings {
    display: none;
  }
  .absent {
    display: none;
  }
  .load {
    font-size: 13px;
  }
  .fields {
    grid-template-columns: 1fr;
    gap: 8px;
  }
  input[type="number"] {
    font-size: 16px;
  }
  .job {
    padding: 12px;
    gap: 9px;
  }
  .job .head {
    gap: 4px 10px;
  }
  .state {
    width: 100%;
  }
}
@container (max-width:460px) {
  .center {
    padding: 14px 12px;
  }
  .metrics {
    grid-template-columns: 1fr 1fr;
    gap: 12px 0;
    padding: 12px 0;
  }
  .metrics div:nth-child(3) {
    border: none;
  }
  .metrics div {
    padding: 0 16px;
  }
  .metrics strong {
    font-size: 22px;
  }
  .settings {
    order: 1;
    padding: 6px;
    font-size: 12px;
  }
  .head > .muted {
    order: 2;
    width: 100%;
  }
  .job .head > .muted {
    width: auto;
    order: 0;
  }
}
</style>
