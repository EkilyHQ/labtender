<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import {
  ArrowDown,
  ArrowUp,
  ChevronRight,
  CircleAlert,
  Download,
  FileBox,
  FolderOpen,
  Layers3,
  ListChecks,
  LoaderCircle,
  Printer,
  Trash2,
  X,
} from "@lucide/vue";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { manager, ManagementDenied } from "./studioRequest";
import { useStudioReadiness } from "./studioReadiness";
import { operationId, queueReceipt } from "./printQueue";
import { type Device, type QueueItem, status, freshness } from "./devices";
import type { TaskTarget } from "./taskDetails";
import { updatedAt } from "./studioHealth";

type Item = QueueItem & { taskId: string; sha256?: string };
type Plan = {
  planId?: string;
  physical: string;
  name: string;
  kind: string;
  model: string;
  migrated: boolean;
  rotation: boolean;
  pending?: string;
  unused?: string;
  revision: number;
  items: Item[];
  provisional?: boolean;
  snapshotAt?: number;
  needsOrder?: boolean;
  incomplete?: boolean;
};
type Job = {
  id: string;
  name: string;
  physical: string;
  status: string;
  plate?: number;
  media?: string;
  job?: number;
  changed: number;
  record?: number;
};
type Calculation = {
  id: string;
  kind: string;
  status: string;
  progress: number;
  name: string;
  version: string;
  input: string;
  attachments: number;
  parameters: {
    model?: string;
    format?: string;
    plate?: string;
    diameter?: string;
    bed?: string;
  };
};
type Board = {
  enabled: boolean;
  revision: number;
  scope?: string;
  readinessKey?: string;
  readOnly?: boolean;
  localWrites?: boolean;
  changed?: number;
  jobCount?: number;
  workCount?: number;
  backgroundCount?: number;
  devices: Plan[];
  jobs: Job[];
  compute: Calculation[];
};
type Source = {
  name: string;
  fingerprint: string;
  revision: number;
  pending: { kind: string }[];
  missing: { name: string }[];
  items: {
    taskId: string;
    task: string;
    plate: number;
    file: { sha: string };
  }[];
};
type Review = { sources: Source[]; snapshot: string | null; physical: string; waiting?: string[] };
type Ordered = Source["items"][number] & { source: string; fingerprint: string };
type ReviewedPlan = Review & { name: string; kind: string; order: Ordered[] };
const endpoint = "/manage/studio/tasks";
const props = defineProps<{ devices: Device[]; offline: boolean }>();
const emit = defineEmits<{
  open: [device: Device];
  files: [];
  settings: [];
  task: [target: TaskTarget];
}>();
const board = ref<Board>();
const pageSize = 40;
const limit = ref(pageSize);
const includeAnalysis = ref(false);
const mode = ref<"queue" | "compute" | "past">("queue");
const keyOf = (d: Device) => d.studioPhysical || d.entityId || d.id;
const current = (key: string) =>
  props.devices.find((d) => keyOf(d) === key && !d.alternateOf);
// The same read projection drives device detail, the timeline and this
// board. Neither a locally empty queue nor a pending cutover hides it.
const plans = computed<Plan[]>(() => {
  if (!board.value || denied.value) return [];
  const registered = new Map(board.value.devices.map(d => [d.physical, d]));
  for (const d of props.devices) {
    if (d.alternateOf || d.kind !== "3d") continue;
    const key = keyOf(d);
    const plan = registered.get(key);
    // A new board scope may arrive before the corresponding overview.
    // Never bring back devices from the previous authorization.
    if ((board.value.enabled && !plan) || plan?.migrated || d.studioPlan) continue;
    const q = d.printQueue;
    registered.set(key, {
      physical: key, name: d.name, kind: d.kind, model: d.model, rotation: false,
      migrated: false, revision: q?.revision ?? 0, ...plan,
      provisional: !plan, needsOrder: q?.needsOrder, incomplete: q?.incomplete || d.queueError,
      snapshotAt: q?.snapshotAt,
      items: q?.items.map(i => ({ ...i, taskId: i.taskId ?? key + "/" + i.id })) ?? plan?.items ?? [],
    });
  }
  return [...registered.values()];
});
const count = computed(() =>
  plans.value.reduce((n, d) => n + d.items.length, 0),
);
const remaining = computed(() => plans.value.filter(p => !p.migrated && !p.provisional));
const past = computed(
  () =>
    board.value?.jobs.filter(
      (r) =>
        !["queued", "confirmed", "claimed", "uncertain"].includes(r.status),
    ) ?? [],
);
const tabs = computed(
  () =>
    [
      { id: "queue", label: "打印队列", count: count.value },
      {
        id: "compute",
        label: "计算与草稿",
        count: board.value?.workCount ?? board.value?.compute.length ?? 0,
      },
      {
        id: "past",
        label: "任务记录",
        count: board.value?.jobCount ?? past.value.length,
      },
    ] as const,
);
function deviceStatus(key: string) {
  const device = current(key);
  if (!device) return "状态待更新";
  if (props.offline || !device.online) return updatedAt(device.updated);
  const label = freshness(device);
  if (label) return label;
  if (["RUNNING", "PAUSE"].includes(device.state) && device.progress != null) {
    const remaining =
      device.state === "RUNNING" && device.minutes != null
        ? " · 剩 " + (duration(device.minutes * 60) || "不到 1 分钟")
        : "";
    return status(device) + " " + device.progress + "%" + remaining;
  }
  return status(device);
}
function detail(job: Job) {
  const device = current(job.physical);
  if (device && job.record)
    emit("task", {
      kind: "record",
      device: device.id,
      task: job.name,
      record: job.record,
    });
}
function when(at: number) {
  return new Date(at * 1000).toLocaleString("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
}
function open(plan: Plan) {
  const device = current(plan.physical);
  if (device) emit("open", device);
}
const jobLabels: Record<string, string> = {
  draft: "切片草稿",
  train: "清床训练",
  analysis: "耗材分析",
};
const labels: Record<string, string> = {
  queued: "排队中",
  waiting: "等待计算",
  running: "计算中",
  cancelled: "已取消",
  not_sent: "未发送",
  accepted: "设备已接受",
  rejected: "设备已拒绝",
  started: "设备已启动",
  finished: "设备报告完成",
  review: "结果待核对",
  failed: "失败",
  done: "计算完成",
  removed: "已移除",
  replaced: "已替换",
  uncertain: "待核对",
};
function duration(seconds?: number | null) {
  if (!seconds) return "";
  const m = Math.ceil(seconds / 60);
  return [
    m >= 60 ? Math.floor(m / 60) + " 小时" : "",
    m % 60 ? (m % 60) + " 分钟" : "",
  ]
    .filter(Boolean)
    .join(" ");
}
const busy = ref(false),
  error = ref(""),
  received = ref(0),
  failed = ref(false);
const { waiting, unavailable, localPaused } = useStudioReadiness(
  () => board.value,
  () => !!board.value?.readOnly,
  refresh,
  (reason) => {
    if (lostAccess(reason)) return;
    discard();
    void refresh();
  },
);
const disconnected = computed(() => props.offline || failed.value || unavailable.value);
const needsQuorum = computed(() => waiting.value || !!board.value?.readOnly);
const offline = computed(() => disconnected.value || needsQuorum.value);
const workUnavailable = computed(
  () => disconnected.value || (needsQuorum.value && (!board.value?.localWrites || localPaused.value)),
);
const pending = ref<{ plan: Plan; item?: Item; batch?: boolean; reviews?: ReviewedPlan[] }>();
const dialog = ref<HTMLDialogElement>();
const accepted = ref(false);
const blocked = computed(() =>
  !pending.value?.reviews?.length || pending.value.reviews.some(
    (review) => !review.snapshot || !!review.waiting?.length ||
      review.sources.some((s) => s.pending.length || s.missing.length)),
);
let timer: number,
  reading = false,
  again = false,
  generation = 0;
const controller = new AbortController();
const denied = ref(false);
function discard() {
  generation++;
  dialog.value?.close();
  pending.value = undefined;
  error.value = "";
  board.value = undefined;
  includeAnalysis.value = false;
  limit.value = pageSize;
}
function lostAccess(e: unknown) {
  if (!(e instanceof ManagementDenied)) return false;
  discard();
  denied.value = true;
  failed.value = true;
  return true;
}
async function refresh() {
  if (busy.value || controller.signal.aborted) return;
  if (reading) {
    again = true;
    return;
  }
  const stamp = generation;
  reading = true;
  try {
    const path =
      endpoint +
      "?window=" +
      limit.value +
      "&background=" +
      Number(includeAnalysis.value);
    const result = await manager<Board>(path, controller.signal);
    if (generation !== stamp || busy.value || controller.signal.aborted) return;
    denied.value = false;
    if (!result.enabled || (board.value && (
      board.value.scope !== result.scope || board.value.readinessKey !== result.readinessKey
    ))) discard();
    if (!board.value?.enabled || result.revision >= board.value.revision)
      board.value = result;
    received.value = Date.now() / 1000;
    failed.value = false;
  } catch (e) {
    if (generation !== stamp || controller.signal.aborted) return;
    lostAccess(e);
    failed.value = true;
  } finally {
    reading = false;
    if (again) {
      again = false;
      void refresh();
    }
  }
}
function more() {
  limit.value += pageSize;
  void refresh();
}
function toggleAnalysis() {
  includeAnalysis.value = !includeAnalysis.value;
  void refresh();
}
onMounted(() => {
  void refresh();
  timer = window.setInterval(refresh, 4500);
});
onBeforeUnmount(() => {
  clearInterval(timer);
  controller.abort();
});
async function act(body: object, path = endpoint) {
  if (busy.value || (path === endpoint ? offline.value : workUnavailable.value)) return;
  const stamp = ++generation;
  busy.value = true;
  error.value = "";
  try {
    await manager(path, controller.signal, body);
    if (stamp === generation) dialog.value?.close();
  } catch (e) {
    if (stamp !== generation || lostAccess(e)) return;
    const info = body as { op?: string; physical?: string; revision?: number };
    if (
      info.op &&
      info.physical &&
      info.revision != null &&
      (await queueReceipt(
        info.op,
        info.physical,
        info.revision,
        plans.value.find(d => d.physical === info.physical)?.planId,
        controller.signal,
      ))
    ) {
      if (stamp === generation) dialog.value?.close();
    } else if (stamp === generation) error.value = String((e as Error).message);
  } finally {
    busy.value = false;
    await refresh();
  }
}
function resume(t: Calculation) {
  return act(
    { input: t.input, version: t.version },
    "/manage/studio/drafts/" + t.id + "/start",
  );
}
function cancelCalculation(t: Calculation) {
  return act({}, "/manage/compute/jobs/" + t.id + "/cancel");
}
function move(plan: Plan, item: Item, position: number) {
  void act({
    action: "position",
    physical: plan.physical,
    revision: plan.revision,
    entry: item.id,
    taskId: item.taskId,
    position,
    op: operationId(),
  });
}
function remove(plan: Plan, item: Item) {
  error.value = "";
  pending.value = { plan, item };
  dialog.value?.showModal();
}
async function review(plan: Plan, batch = false) {
  if (busy.value || disconnected.value) return;
  const stamp = ++generation;
  busy.value = true;
  error.value = "";
  accepted.value = false;
  pending.value = { plan, batch };
  dialog.value?.showModal();
  try {
    const rows = batch
      ? (await manager<{ plans: (Review & {name: string; kind: string})[] }>(
          endpoint, controller.signal, { action: "preview-all" })).plans
      : [{ name: plan.name, kind: plan.kind,
           ...await manager<Review>(endpoint, controller.signal, {action: "preview", physical: plan.physical}) }];
    if (generation !== stamp || controller.signal.aborted) return;
    const reviews = rows.map(row => ({
      ...row,
      order: row.sources.flatMap(s => s.items.map(i => ({
        ...i, source: s.name, fingerprint: s.fingerprint,
      }))),
    }));
    pending.value = { plan, batch, reviews };
  } catch (e) {
    if (stamp === generation && !lostAccess(e)) error.value = (e as Error).message;
  } finally {
    busy.value = false;
    if (generation !== stamp && !denied.value) void refresh();
  }
}
function swap(order: Ordered[], index: number, delta: number) {
  const next = order[index + delta];
  if (next && next.fingerprint !== order[index].fingerprint)
    order.splice(index + delta, 0, ...order.splice(index, 1));
}
function confirm() {
  if (!pending.value) return;
  const { plan, item, batch, reviews } = pending.value;
  if (item)
    void act({
      action: "removed",
      physical: plan.physical,
      revision: plan.revision,
      entry: item.id,
      taskId: item.taskId,
      op: operationId(),
    });
  else if (reviews && accepted.value && !blocked.value) {
    const plans = reviews.map(({physical, snapshot, order}) => ({
      physical, snapshot, order: order.map(r => r.taskId),
    }));
    void act(batch ? { action: "migrate-all", plans, confirmed: true }
                   : { action: "migrate", ...plans[0], confirmed: true });
  }
}
</script>

<template>
  <section class="task-center">
    <div class="row title">
      <h1>任务中心</h1>
      <Button variant="outline" @click="emit('files')"
        ><FolderOpen />选择文件</Button
      >
    </div>
    <div v-if="board?.enabled" class="tabs" aria-label="任务类型" role="group">
      <button
        v-for="t in tabs"
        :key="t.id"
        :aria-pressed="mode === t.id"
        @click="mode = t.id"
      >
        {{ t.label }}<span v-if="t.count">{{ t.count }}</span>
      </button>
    </div>
    <p v-if="error && !pending" role="alert">{{ error }}</p>
    <p v-if="board && (mode === 'queue' ? offline : workUnavailable)" role="status">
      <template v-if="mode === 'queue' && board.readinessKey && !disconnected">
        正在等待其他主机确认，队列暂时只读。
      </template>
      <template v-else>{{ updatedAt(board.changed || received) }} · 只读</template>
    </p>
    <Card v-if="!board" class="blank" as="section" size="panel">
      <template v-if="denied">访问权限已失效，请重新授权。</template>
      <template v-else-if="failed">暂时无法读取任务</template>
      <LoaderCircle v-else class="animate-spin" aria-label="正在读取任务" />
    </Card>
    <Card v-else-if="!board.enabled && !plans.length" class="blank" as="section" size="panel">
      <ListChecks /><b>在所有设备上查看同一份任务</b>
      <p>请先在工作室中核对并开启共享。</p>
      <Button variant="outline" @click="emit('settings')">打开设置</Button>
    </Card>
    <template v-else-if="!board.enabled || mode === 'queue'">
      <div v-if="board.localWrites && remaining.length > 1" class="line">
        <div class="grow">
          <b>统一管理原队列</b>
          <p>一次核对 {{ remaining.length }} 台设备的排队顺序和发送记录。</p>
        </div>
        <Button variant="outline" :disabled="disconnected || busy"
          @click="review(remaining[0], true)">核对全部</Button>
      </div>
      <Card v-if="!plans.length" class="blank" as="section" size="panel">
        <Printer /><b>还没有可用的打印机</b>
        <Button variant="outline" @click="emit('settings')"
          >查看设备设置</Button
        >
      </Card>
      <Card
        v-for="plan in plans"
        :key="plan.physical"
        as="section"
        class="plan"
        size="panel"
      >
        <header>
          <span class="tile"><Printer /></span>
          <div class="grow">
            <h2>{{ plan.name }}</h2>
            <p>
              {{ deviceStatus(plan.physical) }}
              <template v-if="plan.snapshotAt"> · 队列{{ updatedAt(plan.snapshotAt) }}</template>
              <template v-if="plan.items.length">
                · {{ plan.items.length }} 项排队</template
              >
            </p>
          </div>
          <Button
            v-if="current(plan.physical)"
            variant="ghost"
            @click="open(plan)"
            >查看设备<ChevronRight
          /></Button>
        </header>
        <div v-if="plan.rotation || plan.pending" class="notice">
          <CircleAlert />
          <Button
            v-if="plan.unused"
            variant="outline"
            :disabled="offline || busy"
            @click="
              act({
                action: 'withdraw',
                physical: plan.physical,
                attempt: plan.unused,
                revision: plan.revision,
              })
            "
          >
            撤销未发送的确认
          </Button>
          <span>{{
            plan.rotation
              ? "请更换打印机访问码，在工作室设置中重新核验。"
              : plan.pending === "uncertain"
                ? "上次发送结果待核对。请先检查实机，暂勿再次发送。"
                : "正在核对本次操作，队列已锁定。"
          }}</span>
        </div>
        <p v-if="plan.incomplete" class="empty">部分任务待更新</p>
        <div v-if="!plan.migrated && !plan.provisional" class="line">
          <span class="grow">{{
            plan.kind === "photo"
              ? "核对原连接后统一管理照片打印记录"
              : plan.needsOrder ? "请确认合并后的任务顺序" : "核对原队列后即可统一排序"
          }}</span>
          <Button
            variant="outline"
            :disabled="disconnected || busy || !!plan.pending"
            @click="review(plan)"
            >{{ plan.kind === "photo" ? "核对连接" : "核对队列" }}</Button
          >
        </div>
        <div v-else-if="plan.provisional && current(plan.physical)?.printQueue?.provisional" class="line">
          <span class="grow">{{ plan.needsOrder ? "合并顺序待确认" : "核对共享后可统一管理" }}</span>
          <Button variant="outline" @click="emit('settings')">工作室设置</Button>
        </div>
        <p v-else-if="plan.kind === 'photo'" class="empty">
          照片需在已配置的连接上确认发送，工作室仅保留任务记录。
        </p>
        <p v-else-if="!plan.items.length" class="empty">暂无排队任务</p>
        <div
          v-for="(item, i) in plan.items"
          :key="item.taskId"
          class="line job"
        >
          <span class="index">{{ i + 1 }}</span>
          <div class="grow">
            <b>{{ item.task }}</b>
            <p>
              第 {{ item.plate }} 盘<span v-if="item.seconds">
                · 预计 {{ duration(item.seconds) }}</span
              >
            </p>
          </div>
          <Button v-if="current(plan.physical)?.printQueue?.items.some(t => t.id === item.id)" variant="ghost"
            @click="emit('task', {kind:'queue', device:current(plan.physical)!.id, entry:item.id, task:item.task,
              ...(plan.migrated || item.studioAsset ? {taskId:item.taskId, physical:plan.physical} : {})})">
            查看任务<ChevronRight/>
          </Button>
          <div v-if="plan.migrated" class="actions">
            <a
              :href="endpoint + '/' + item.taskId + '/download'"
              :aria-label="'下载 ' + item.task"
              title="下载切片"
              ><Download
            /></a>
            <Button
              variant="ghost"
              size="icon"
              :aria-label="'上移 ' + item.task"
              :disabled="!i || busy || offline || !!plan.pending"
              @click="move(plan, item, i - 1)"
              ><ArrowUp
            /></Button>
            <Button
              variant="ghost"
              size="icon"
              :aria-label="'下移 ' + item.task"
              :disabled="
                i === plan.items.length - 1 || busy || offline || !!plan.pending
              "
              @click="move(plan, item, i + 1)"
              ><ArrowDown
            /></Button>
            <Button
              variant="ghost"
              size="icon"
              :aria-label="'移除 ' + item.task"
              :disabled="busy || offline || !!plan.pending"
              @click="remove(plan, item)"
              ><Trash2
            /></Button>
          </div>
        </div>
      </Card>
    </template>
    <Card v-else-if="mode === 'compute'" as="section" size="panel" class="plan">
      <Button
        v-if="board.backgroundCount"
        variant="ghost"
        :aria-pressed="includeAnalysis"
        :disabled="busy"
        @click="toggleAnalysis"
        >{{ includeAnalysis ? "隐藏耗材分析" : "显示耗材分析" }} ·
        {{ board.backgroundCount }}</Button
      >
      <div v-if="!board.compute.length" class="blank">
        <Layers3 /><b>暂无计算任务或草稿</b>
      </div>
      <div v-for="t in board.compute" :key="t.id" class="line">
        <span class="tile"><Layers3 /></span>
        <div class="grow">
          <b>{{ t.name || jobLabels[t.kind] || "模型切片" }}</b>
          <p>
            {{ t.status === "saved" ? "草稿" : labels[t.status]
            }}<template v-if="t.status === 'running'">
              · {{ t.progress }}%</template
            >
            <template v-if="t.kind === 'train'"> · {{ t.version }}</template>
            <template v-else-if="t.kind === 'analysis'">
              · 第 {{ t.parameters.plate }} 盘</template
            >
            <template v-else>
              · {{ t.parameters.model }} · 第
              {{ t.parameters.plate }} 盘</template
            >
            <template v-if="t.parameters.diameter">
              · {{ t.parameters.diameter }}&nbsp;mm</template
            >
          </p>
          <details v-if="t.kind === 'slice' || t.kind === 'draft'">
            <summary class="cursor-pointer text-xs mt-1 text-muted-foreground">
              参数和原件
            </summary>
            <p>
              {{ t.parameters.format?.toUpperCase() }} · {{ t.version }}
              <template v-if="t.parameters.bed">
                ·
                {{
                  t.parameters.bed === "smooth" ? "光面板" : "纹理板"
                }}</template
              >
            </p>
            <a
              class="inline-flex gap-1 items-center"
              :href="'/manage/studio/inputs/' + t.id + '/0'"
              download
              ><Download />下载模型</a
            >
            <a
              v-for="n in t.attachments"
              :key="n"
              :href="'/manage/studio/inputs/' + t.id + '/' + n"
              download
              >附件 {{ n }}</a
            >
          </details>
        </div>
        <a
          v-if="t.kind === 'slice' && t.status === 'done'"
          :href="'/manage/compute/jobs/' + t.id + '/download'"
          download="任务.gcode.3mf"
          ><Download />下载产物</a
        >
        <Button
          v-if="t.status === 'saved'"
          :disabled="busy || workUnavailable"
          variant="outline"
          @click="resume(t)"
          >继续切片</Button
        >
        <Button
          v-if="t.status === 'waiting' || t.status === 'running'"
          :disabled="busy || workUnavailable"
          variant="outline"
          @click="cancelCalculation(t)"
          >取消计算</Button
        >
      </div>
      <Button
        v-if="(board.workCount ?? 0) > board.compute.length"
        variant="outline"
        :disabled="busy"
        @click="more"
        >加载更多计算任务</Button
      >
    </Card>
    <Card v-else class="plan" as="section" size="panel">
      <div v-if="!past.length" class="blank">
        <FileBox /><b>暂无任务记录</b>
      </div>
      <div v-for="job in past" :key="job.id" class="line">
        <span class="tile"><FileBox /></span>
        <div class="grow">
          <b>{{ job.name }}</b>
          <p>
            {{ plans.find((d) => d.physical === job.physical)?.name }} ·
            <template v-if="job.media"
              >{{ job.media.includes("4x6") ? "4 × 6 英寸" : "3 × 3 英寸"
              }}<template v-if="job.job"> · #{{ job.job }}</template></template
            ><template v-else>第 {{ job.plate }} 盘</template> ·
            {{ labels[job.status] }}
          </p>
        </div>
        <span class="when">{{ when(job.changed) }}</span>
        <Button
          v-if="job.record && current(job.physical)"
          variant="ghost"
          @click="detail(job)"
          >详情</Button
        >
        <a
          v-if="!job.media"
          :href="endpoint + '/' + job.id + '/download'"
          aria-label="下载切片"
          ><Download
        /></a>
      </div>
      <Button
        v-if="(board.jobCount ?? 0) > board.jobs.length"
        variant="outline"
        :disabled="busy"
        @click="more"
        >加载更多记录</Button
      >
    </Card>
    <dialog
      ref="dialog"
      aria-labelledby="task-review"
      @close="
        pending = undefined;
        error = '';
      "
      @cancel="busy && $event.preventDefault()"
    >
      <template v-if="pending">
        <header>
          <h2 id="task-review">
            {{
              pending.item
                ? "移除排队任务"
                : pending.batch
                  ? "统一工作室队列"
                : pending.plan.kind === "photo"
                  ? "核对照片打印连接"
                  : "核对原队列"
            }}
          </h2>
          <Button
            variant="ghost"
            size="icon"
            aria-label="关闭"
            :disabled="busy"
            @click="dialog?.close()"
            ><X
          /></Button>
        </header>
        <p v-if="pending.item">
          从 {{ pending.plan.name }} 的队列移除「{{ pending.item.task }}」第
          {{ pending.item.plate }} 盘？文件和历史记录会保留。
        </p>
        <template v-else-if="pending.reviews">
          <section v-for="{physical, waiting, kind, name, sources, order} in pending.reviews" :key="physical">
          <p v-if="waiting?.length" role="alert">
            还有 {{ waiting.join("、") }} 未完成核对。已保留现有队列，暂不切换。
          </p>
          <b>{{ name }}</b>
          <p v-if="kind === 'photo'">请确认没有待核对的发送请求。只共享发送记录，不保存原图。</p>
          <p v-else-if="!blocked && !order.length">原队列为空。</p>
          <p v-else-if="!blocked && sources.filter(s => s.items.length).length > 1">
            请核对这 {{ order.length }} 项任务的合并顺序。每个原队列内的顺序保持不变。
          </p>
          <p v-else-if="!blocked">保留原队列中的 {{ order.length }} 项任务及其顺序。</p>
          <div
            v-for="source in sources.filter(s => s.items.length || s.pending.length || s.missing.length)"
            :key="source.fingerprint"
            class="source"
          >
            <span>{{ source.name }} · {{ source.items.length }} 项</span>
            <span
              v-if="source.pending.length || source.missing.length"
              role="alert"
            >
              <template v-if="source.pending.some(p => p.kind === 'unmapped')">有旧任务未能匹配打印机，请在原主机核对设备。 </template>
              {{ source.pending.length }} 项待核对，{{ source.missing.length }}
              项缺少原件
            </span>
          </div>
          <div v-for="(row, i) in order" :key="row.taskId" class="line">
            <span class="index">{{ i + 1 }}</span>
            <div class="grow">
              <b>{{ row.task }}</b>
              <p>
                {{ row.source }} · 第 {{ row.plate }} 盘 ·
                {{ row.file.sha.slice(0, 8) }}
              </p>
            </div>
            <Button
              size="icon"
              variant="ghost"
              aria-label="提前"
              :disabled="
                busy || !i || order[i - 1].fingerprint === row.fingerprint
              "
              @click="swap(order, i, -1)"
              ><ArrowUp
            /></Button>
            <Button
              size="icon"
              variant="ghost"
              aria-label="延后"
              :disabled="
                busy ||
                i === order.length - 1 ||
                order[i + 1].fingerprint === row.fingerprint
              "
              @click="swap(order, i, 1)"
              ><ArrowDown
            /></Button>
          </div>
          </section>
          <label class="agree" v-if="!blocked"
            ><input type="checkbox" v-model="accepted" :disabled="busy" />
            <span v-if="pending.batch"
              >我已核对任务顺序和发送记录，确认没有未决请求。原队列将设为只读，今后由工作室统一管理。此次操作不会开印。</span>
            <span v-else-if="pending.plan.kind === 'photo'"
              >我已核对所有可发送照片的主机，确认没有未决请求。同意今后每次发送都由工作室核对。此次操作不会开印。</span
            >
            <span v-else
              >我已核对以上顺序和所有可操作该设备的主机。同意将原队列设为只读，今后统一在工作室管理。此次操作不会开印。</span
            >
          </label>
          <p v-else>请先核对旧任务和设备回执，补齐原件后再试。</p>
        </template>
        <p v-if="busy" role="status">正在核对，请稍候…</p>
        <p v-if="error" role="alert">{{ error }}</p>
        <p v-else-if="board?.readinessKey && offline" role="status">
          {{ disconnected ? "连接中断，暂时无法确认。" : "正在等待其他主机确认，队列暂时只读。" }}
        </p>
        <footer>
          <Button variant="outline" :disabled="busy" @click="dialog?.close()"
            >取消</Button
          >
          <Button
            v-if="pending.item || pending.reviews"
            :variant="pending.item ? 'destructive' : 'default'"
            :disabled="
              busy || offline || (!pending.item && (!accepted || blocked))
            "
            @click="confirm"
          >
            {{
              pending.item
                ? "确认移除"
                : pending.batch
                  ? "确认统一队列"
                : pending.plan.kind === "photo"
                  ? "统一发送记录"
                  : "切换到工作室队列"
            }}
          </Button>
        </footer>
      </template>
    </dialog>
  </section>
</template>

<style scoped>
.task-center {
  display: grid;
  gap: 18px;
  min-width: 0;
}
.title {
  margin-bottom: 0;
  justify-content: space-between;
}
.tabs,
header,
.line,
.actions,
.source,
footer,
.notice,
.agree,
a {
  display: flex;
  align-items: center;
  gap: 12px;
}
.tabs {
  border-bottom: 1px solid var(--border);
  gap: 24px;
  overflow: auto;
}
.tabs button {
  position: relative;
  color: var(--muted-foreground);
  padding: 0 0 12px;
  font-weight: 550;
  font-size: 14px;
  white-space: nowrap;
}
.tabs button[aria-pressed="true"] {
  color: var(--foreground);
}
.tabs button[aria-pressed="true"]::after {
  content: "";
  position: absolute;
  bottom: 0;
  left: 0;
  width: 100%;
  height: 2px;
  background: var(--primary);
}
.tabs span {
  margin-left: 6px;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.plan {
  padding: 0 22px;
  gap: 0;
  overflow: hidden;
}
header {
  padding: 18px 0;
  height: auto;
  border-bottom: none;
  justify-content: space-between;
}
header p {
  text-wrap: balance;
}
h2 {
  font-size: 16px;
  font-weight: 620;
  margin: 0;
  overflow-wrap: anywhere;
}
b {
  font-weight: 570;
  overflow-wrap: anywhere;
}
p {
  font-size: 13px;
  color: var(--muted-foreground);
  margin: 3px 0 0;
  line-height: 1.6;
}
.grow {
  flex: 1;
  min-width: 0;
}
.tile,
.index {
  display: grid;
  place-items: center;
  flex: none;
  width: 36px;
  height: 36px;
}
.tile {
  background: var(--accent);
  color: var(--accent-foreground);
  border-radius: 10px;
}
.tile svg {
  width: 19px;
  height: 19px;
}
.line,
.empty {
  padding: 16px 0;
  font-size: 14px;
}
header + .line,
.line + .line,
.empty,
.notice + .line {
  border-top: 1px solid var(--border);
}
.index,
.when {
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  color: var(--muted-foreground);
}
.actions {
  gap: 3px;
}
a {
  font-size: 13px;
  gap: 5px;
  padding: 8px;
  border-radius: 8px;
  color: var(--foreground);
}
a:hover {
  background: var(--muted);
}
a svg,
.notice svg {
  flex: none;
  width: 16px;
  height: 16px;
}
.blank {
  display: grid;
  place-items: center;
  text-align: center;
  gap: 12px;
  padding: 48px 16px;
}
.blank > svg {
  height: 28px;
  width: 28px;
  color: var(--muted-foreground);
}
.notice {
  color: var(--warning);
  font-size: 14px;
  margin-bottom: 14px;
}
[role="alert"] {
  color: var(--destructive);
}
dialog {
  color: var(--foreground);
  background: var(--card);
  border: 1px solid var(--border);
  padding: 0 22px 20px;
  margin: auto;
  width: min(520px, calc(100% - 28px));
  max-height: 85dvh;
  overflow: auto;
  border-radius: 16px;
}
dialog::backdrop {
  background: #0e1c344d;
}
dialog section + section {
  border-top: 1px solid var(--border);
  padding-top: 14px;
  margin-top: 10px;
}
dialog p,
.agree {
  font-size: 14px;
  color: var(--foreground);
}
footer {
  margin-top: 22px;
  justify-content: flex-end;
}
.agree {
  align-items: start;
  padding: 14px;
  background: var(--muted);
  border-radius: 10px;
  line-height: 1.6;
  margin-top: 12px;
  cursor: pointer;
}
.agree input {
  width: 16px;
  height: 16px;
  flex: none;
  margin-top: 3px;
}
.source {
  font-size: 13px;
  flex-wrap: wrap;
  justify-content: space-between;
  margin: 10px 0;
}
@media (max-width: 620px) {
  .task-center {
    gap: 14px;
  }
  .plan {
    padding: 0 14px;
  }
  dialog {
    padding: 0 16px 16px;
    max-height: 90dvh;
  }
  dialog .line {
    padding-block: 10px;
  }
  dialog footer {
    margin-top: 14px;
  }
  .line {
    gap: 7px;
  }
  .job {
    display: grid;
    grid-template-columns: 22px minmax(0, 1fr) auto;
    row-gap: 6px;
  }
  .job > .grow {
    grid-column: 2 / -1;
  }
  .job > button {
    grid-column: 1 / 3;
    justify-self: start;
    padding-inline: 4px;
  }
  .index {
    width: 22px;
  }
  .actions {
    grid-column: 3;
    justify-content: end;
    gap: 7px;
  }
  .when {
    max-width: 48px;
    text-align: end;
  }
  .tabs {
    gap: 17px;
  }
  .tabs button {
    font-size: 13px;
  }
  header {
    gap: 9px;
    padding: 14px 0;
  }
}
</style>
