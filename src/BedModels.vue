<script setup lang="ts">
import { NativeSelect } from "@/components/ui/native-select";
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
  AlertTriangle,
  ChevronDown,
  RefreshCw,
  ScanEye,
  Send,
  History,
  Play,
  Check,
  Pause,
} from "@lucide/vue";
import { date } from "./dataset";
import { bedAI, taskID, type BedModelsStatus } from "./bedAI";
import { transportName } from "./topology";

const props = defineProps<{ revision: number }>();
const emit = defineEmits<{ models: [mapping: Record<string, string>] }>();
const state = shallowRef<BedModelsStatus>();
const expanded = ref(false);
const camera = ref(""),
  trainer = ref(""),
  peer = ref(""),
  version = ref("");
const busy = ref(""),
  issue = ref(""),
  message = ref("");
const controller = new AbortController();
let timer: number | undefined,
  epoch = 0;
const device = computed(() =>
  state.value?.cameras.find((d) => d.camera === camera.value),
);
const selected = computed(() =>
  device.value?.versions.find((v) => v.version === version.value),
);
const metrics = computed(() => selected.value?.metrics);
const active = computed(
  () =>
    state.value?.cameras.filter(
      (d) =>
        d.active &&
        d.versions.some((v) => v.version === d.active && !v.damaged),
    ).length || 0,
);
const workers = computed(
  () => state.value?.workers.filter((w) => w.capability === "bed-train") || [],
);
const receivers = computed(
  () =>
    state.value?.workers.filter(
      (w) => w.capability === "bed-infer" && w.transport !== "local",
    ) || [],
);
const inProgress = (s: string) => !["ready", "failed", "cancelled"].includes(s);
const job = computed(() =>
  state.value?.jobs.filter((j) => j.camera === camera.value).at(-1),
);
const running = computed(() => !!job.value && inProgress(job.value.phase));
const labels: Record<string, string> = {
  waiting: "等待主机空闲",
  sending: "正在传输",
  checking: "正在检查样本",
  training: "正在训练",
  validating: "正在验证",
  retrieving: "正在取回结果",
  reconnecting: "连接中断，正在核对任务",
  retrying: "正在重新分配",
  ready: "训练完成，版本已保存",
  failed: "任务未完成",
  cancelled: "任务已取消",
};
function changeCamera() {
  version.value =
    device.value?.active || device.value?.versions[0]?.version || "";
  message.value = "";
  issue.value = "";
}
function schedule() {
  clearTimeout(timer);
  if (
    !controller.signal.aborted &&
    state.value?.jobs.some((j) => inProgress(j.phase))
  )
    timer = window.setTimeout(refresh, 1100);
}
async function refresh() {
  const token = ++epoch;
  try {
    const res = await bedAI<BedModelsStatus>(controller.signal);
    if (epoch !== token) return;
    const old = job.value;
    state.value = res;
    if (!device.value) {
      camera.value = res.cameras[0]?.camera || "";
      changeCamera();
    }
    if (
      !selected.value ||
      (old &&
        inProgress(old.phase) &&
        job.value?.action === "train" &&
        job.value.phase === "ready")
    ) {
      version.value = device.value?.versions[0]?.version || "";
    }
    if (!workers.value.some((w) => w.node === trainer.value))
      trainer.value = "";
    if (!receivers.value.some((w) => w.node === peer.value))
      peer.value = receivers.value[0]?.node || "";
    emit(
      "models",
      Object.fromEntries(
        res.cameras
          .filter((d) => res.enabled && d.device && d.active)
          .map((d) => [d.device!, d.camera]),
      ),
    );
    issue.value = "";
  } catch {
    if (epoch === token) issue.value = "无法获取模型状态，请刷新重试。";
  } finally {
    if (epoch === token) schedule();
  }
}
onMounted(refresh);
watch(
  () => props.revision,
  () => {
    if (expanded.value && !busy.value) void refresh();
  },
);
onBeforeUnmount(() => {
  controller.abort();
  clearTimeout(timer);
});
async function change(action: string, params: object) {
  if (!device.value || busy.value) return;
  clearTimeout(timer);
  ++epoch;
  busy.value = action;
  message.value = issue.value = "";
  try {
    await bedAI(controller.signal, { action, camera: camera.value, ...params });
    if (action === "activate" || action === "rollback") {
      const chosen = (params as { version: string | null }).version;
      version.value = chosen || version.value;
      message.value = !chosen
        ? "已停止使用模型"
        : action === "rollback"
          ? "已回滚到所选版本"
          : "已在本机启用";
    }
    await refresh();
  } catch (e) {
    issue.value =
      e instanceof Error && e.name === "Error"
        ? e.message
        : "未能确认操作结果，请刷新模型状态。";
    schedule();
  } finally {
    busy.value = "";
  }
}
function pick(action: "activate" | "rollback" | "stop") {
  const d = device.value!;
  void change(action === "rollback" ? "rollback" : "activate", {
    version:
      action === "stop"
        ? null
        : action === "rollback"
          ? d.previous
          : version.value,
    expected: d.active,
  });
}
</script>
<template>
  <div
    class="models mt-2.5 border border-border bg-card text-xs text-muted-foreground"
  >
    <button
      class="toggle"
      :aria-expanded="expanded"
      @click="
        expanded = !expanded;
        if (expanded && !busy) refresh();
      "
    >
      <ScanEye /><strong>清床辅助判断</strong>
      <span v-if="state">{{
        state.enabled
          ? active
            ? active + " 台已启用"
            : "未选用模型"
          : "本机未启用"
      }}</span>
      <ChevronDown class="push" />
    </button>
    <div class="inside border-t border-t-hairline" v-if="expanded">
      <div class="bar flex-wrap min-w-0">
        <NativeSelect
          aria-label="清床模型设备"
          v-model="camera"
          v-if="device"
          :disabled="!!busy"
          @change="changeCamera"
        >
          <option v-for="d in state?.cameras" :key="d.camera" :value="d.camera">
            {{ d.name || "已接收 · " + d.camera.slice(0, 8) }}
          </option>
        </NativeSelect>
        <span v-if="device?.device || device?.studio"
          >共享标注 · 空板 {{ device.clear }} 张 · 有物品
          {{ device.occupied }} 张</span
        >
        <Button
          variant="ghost"
          size="icon"
          class="push icon"
          aria-label="刷新模型状态"
          @click="refresh"
          :disabled="!!busy"
        >
          <RefreshCw />
        </Button>
      </div>
      <div v-if="issue" class="warning" role="alert">
        <AlertTriangle />{{ issue }}
      </div>
      <p v-if="state && !device">
        在采集照片的主机上发起训练。其他主机可以在「设置 → 工作室 →
        本机」中启用清床模型训练。
      </p>
      <div
        v-else-if="device && state"
        class="columns mt-3 grid gap-5 border-t border-t-hairline pt-4"
      >
        <div>
          <h3>模型版本</h3>
          <div class="bar flex-wrap min-w-0" v-if="selected">
            <NativeSelect
              aria-label="模型版本"
              v-model="version"
              :disabled="!!busy"
              class="stretch"
              @change="message = ''"
            >
              <option
                v-for="v in device.versions"
                :key="v.version"
                :value="v.version"
              >
                {{ date(v.created).slice(5, 16) }} · {{ v.version.slice(0, 8)
                }}{{
                  v.damaged
                    ? " · 损坏"
                    : v.version === device.active
                      ? " · 当前"
                      : ""
                }}
              </option>
            </NativeSelect>
          </div>
          <p v-else>
            还没有模型。标注不同打印任务的空板和有物品照片，再开始训练。
          </p>
          <p v-if="selected?.damaged" class="warning">
            校验失败，请选用其他版本。
          </p>
          <div v-else-if="metrics && selected" class="quality">
            <div
              class="figures grid bg-muted px-0.5 py-3 mx-0 my-2.5 text-2xs text-center"
            >
              <div>
                <b>{{ metrics.train }}</b>训练照片
              </div>
              <div>
                <b>{{ metrics.validation }}</b>验证照片
              </div>
              <div :class="{ risk: metrics.falseClear > 0 }">
                <b>{{
                  metrics.occupied
                    ? metrics.falseClear + " / " + metrics.occupied
                    : "—"
                }}</b>有物误判为空板
              </div>
            </div>
            <div
              class="confidence text-success font-semibold"
              :class="{ limited: !selected.clearAllowed }"
            >
              <Check v-if="selected.clearAllowed" /><AlertTriangle v-else />
              {{
                selected.clearAllowed
                  ? "允许提示可能为空板"
                  : "验证未通过，仅提示残留或转人工"
              }}
            </div>
            <details>
              <summary>查看验证与样本明细</summary>
              <p>
                训练集有空板
                {{ metrics.train - metrics.trainOccupied }} 张、有物品
                {{ metrics.trainOccupied }} 张。 验证集有空板
                {{ metrics.validation - metrics.occupied }} 张、有物品
                {{ metrics.occupied }} 张。
              </p>
              <p>
                共 {{ metrics.groups }} 组打印任务，留出
                {{ metrics.validationGroups }} 组验证，其中
                {{ metrics.occupiedGroups }} 组有物品。与标注一致
                {{ metrics.correct }} 张，转人工 {{ metrics.uncertain }} 张。{{
                  metrics.linkedByTime
                }}
                张照片按时间关联任务。
              </p>
              <p v-if="!selected.clearAllowed">
                启用空板提示需要验证集中至少 3
                组任务有物品，未把有物品的板判为空板，且正确识别过空板。
              </p>
              <p>
                共 {{ metrics.total }} 张。排除偏暗
                {{ metrics.dark }} 张、对比度不足
                {{ metrics.flat }} 张、无法分组
                {{ metrics.ungrouped }} 张、未确定标注
                {{ metrics.unlabeled }} 张、相似
                {{ metrics.similar }} 张、标注冲突 {{ metrics.conflicts }} 张。
              </p>
            </details>
          </div>
          <div
            class="bar options flex-wrap min-w-0 mt-3.5"
            v-if="selected && state.enabled"
          >
            <Button
              class="primary"
              v-if="device.active !== version"
              :disabled="!!busy || selected.damaged"
              @click="pick('activate')"
            >
              启用此版本
            </Button>
            <Button
              variant="link"
              size="action"
              v-else
              :disabled="!!busy"
              @click="pick('stop')"
            >
              <Pause />停用模型
            </Button>
            <Button
              variant="link"
              size="action"
              v-if="device.previous"
              :title="device.previous"
              :disabled="!!busy"
              @click="pick('rollback')"
            >
              <History />回滚到 {{ device.previous.slice(0, 8) }}
            </Button>
          </div>
          <p v-if="!state.enabled">
            在「设置 → 工作室 → 本机」启用清床辅助判断，选用模型后即可离线判断。
          </p>
          <p v-if="message" role="status">{{ message }}</p>
        </div>
        <div>
          <template v-if="device.device || device.studio">
            <h3>训练主机</h3>
            <div class="bar flex-wrap min-w-0" v-if="workers.length">
              <NativeSelect
                aria-label="训练主机"
                v-model="trainer"
                :disabled="!!busy || running"
                class="stretch"
              >
                <option value="">自动选择空闲主机</option>
                <option v-for="w in workers" :key="w.node" :value="w.node">
                  {{ w.name }} ·
                  {{
                    w.transport === "local"
                      ? "本机"
                      : transportName(w.transport)
                  }}{{ w.busy ? " · 忙碌" : "" }}
                </option>
              </NativeSelect>
              <Button
                class="primary"
                :disabled="
                  !!busy || running || device.clear < 3 || device.occupied < 3
                "
                @click="
                  change('train', { id: taskID(), target: trainer || null })
                "
              >
                <Play />{{ busy === "train" ? "读取样本中" : "开始训练" }}
              </Button>
            </div>
            <div v-else>
              <p>
                暂无可用训练主机。可在空闲电脑的「设置 → 工作室 →
                本机」启用清床模型训练。排队后将等待符合要求的工作站上线。
              </p>
              <Button
                class="primary"
                :disabled="
                  !!busy || running || device.clear < 3 || device.occupied < 3
                "
                @click="change('queue-train', { id: taskID(), target: null })"
              >
                <Play />排队等待
              </Button>
            </div>
            <p>
              {{ device.studio ? "使用工作室内这台设备的共享标注。" : "仅使用本机采集并共享的标注照片。" }}
              发送画面特征和标签，按打印任务分组验证。至少需
              6 组任务，训练集每类至少 3 张。
            </p>
          </template>
          <template v-if="selected && !selected.damaged">
            <h3>分发模型</h3>
            <div class="bar flex-wrap min-w-0" v-if="receivers.length">
              <NativeSelect
                aria-label="接收主机"
                v-model="peer"
                class="stretch"
                :disabled="!!busy || running"
              >
                <option v-for="w in receivers" :key="w.node" :value="w.node">
                  {{ w.name }} ·
                  {{
                    w.transport === "local"
                      ? "本机"
                      : transportName(w.transport)
                  }}{{ w.busy ? " · 忙碌" : "" }}
                </option>
              </NativeSelect>
              <Button
                variant="soft"
                class="outline-action"
                @click="
                  change('distribute', { id: taskID(), target: peer, version })
                "
                :disabled="!!busy || running || !peer"
              >
                <Send />发送版本
              </Button>
            </div>
            <p>
              {{
                receivers.length
                  ? "接收方需手动启用，现用版本保持不变。"
                  : "暂无其他启用清床辅助判断的在线主机。"
              }}
            </p>
          </template>
          <div
            class="job"
            v-if="job"
            role="status"
            :class="{ warning: job.phase === 'failed' }"
          >
            <div class="bar flex-wrap min-w-0">
              <b>{{
                job.phase === "ready" && job.action === "distribute"
                  ? "接收主机已保存"
                  : labels[job.phase] || job.phase
              }}</b>
              <span>{{ job.worker }}</span><span v-if="job.attempts > 1"
                >第 {{ job.attempts }} 次</span
              >
              <span class="push" v-if="running && job.progress"
                >{{ job.progress }}%</span
              >
            </div>
            <template v-if="running">
              <progress
                max="100"
                :value="job.progress || undefined"
                aria-label="计算进度"
              />
              <Button
                variant="secondary"
                :disabled="!!busy"
                @click="change('cancel', { id: job.id })"
              >
                取消任务
              </Button>
            </template>
            <p v-if="job.message">{{ job.message }}</p>
            <p v-if="job.phase === 'waiting' && job.reasons?.length">
              已等 {{ Math.floor((job.waiting || 0) / 60) }} 分钟 ·
              {{
                job.reasons
                  .map((r) => [r.name, r.reason].filter(Boolean).join(" · "))
                  .join("，")
              }}
            </p>
          </div>
        </div>
      </div>
      <p class="foot">
        结果仅供参考。照片仍由人工标注，每次开印前请本人确认打印板已清空。
      </p>
    </div>
  </div>
</template>
<style scoped>
.models {
  border-radius: 13px;
}
.bar,
.confidence,
.warning,
.toggle {
  display: flex;
  align-items: center;
  gap: 8px;
}
svg {
  height: 17px;
  width: 17px;
  flex: none;
}
.toggle {
  min-height: 45px;
  width: 100%;
  text-align: left;
  padding: 8px 16px;
  color: inherit;
  flex-wrap: wrap;
}
.toggle strong,
.toggle svg:first-child,
h3 {
  color: var(--foreground);
}
.toggle[aria-expanded="true"] svg:last-child {
  transform: rotate(180deg);
}
button.toggle:hover {
  color: var(--accent-foreground);
}
.inside {
  padding: 12px 16px 14px;
}
.bar select {
  background: var(--card);
  border: 1px solid var(--input);
  border-radius: 10px;
  height: 36px;
  min-width: 0;
  max-width: 100%;
  padding: 0 28px 0 10px;
  color: var(--foreground);
  text-overflow: ellipsis;
}
.stretch {
  flex: 1 1 144px;
}
.columns {
  grid-template-columns: 1.1fr 1fr;
}
.columns > div {
  min-width: 0;
}
.columns > div + div {
  border-left: 1px solid var(--hairline);
  padding-left: 20px;
}
select {
  font: inherit;
}
.options {
  gap: 15px;
}
h3 {
  font-size: 14px;
  line-height: 1.5;
  margin: 0 0 9px;
}
h3:not(:first-child) {
  margin-top: 18px;
}
p {
  line-height: 1.62;
  margin: 8px 0 0;
}
.foot {
  border-top: 1px solid var(--hairline);
  padding-top: 12px;
  margin-top: 16px;
  font-size: 12px;
}
.warning,
.confidence.limited {
  color: var(--warning);
}
.figures {
  grid-template-columns: 1fr 1fr 1.45fr;
  border-radius: 11px;
}
.figures div + div {
  border-left: 1px solid var(--border);
}
.figures b {
  display: block;
  font-size: 18px;
  font-variant-numeric: tabular-nums;
  color: var(--foreground);
  line-height: 1.45;
}
.figures .risk b {
  color: var(--destructive);
}
.confidence {
  gap: 5px;
}
.job {
  display: block;
  background: var(--muted);
  padding: 10px 12px;
  margin-top: 12px;
  border-radius: 10px;
}
.job.warning {
  background: var(--warning-soft);
}
progress {
  width: 100%;
  height: 6px;
  accent-color: var(--accent-foreground);
  margin: 8px 0;
}
summary {
  cursor: pointer;
  font-size: 12px;
  margin-top: 8px;
}
@container photos (max-width:710px) {
  .columns {
    grid-template-columns: minmax(0, 1fr);
    gap: 15px;
  }
  .columns > div + div {
    padding: 14px 0 0;
    border: 0;
    border-top: 1px solid var(--hairline);
  }
  .bar select {
    max-width: 100%;
  }
  .inside {
    padding: 12px;
  }
}
</style>
