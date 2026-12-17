<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount, nextTick } from "vue";
import type { Device } from "./devices";
import StepPreview from "./StepPreview.vue";
import FileDownload from "./FileDownload.vue";
import {
  ChevronRight,
  History,
  ListOrdered,
  Layers3,
  Box,
  LoaderCircle,
} from "lucide-vue-next";
import FileSlice from "./FileSlice.vue";
import HostSlice from "./HostSlice.vue";
import JobPreview from "./JobPreview.vue";
import TaskDialog from "./TaskDialog.vue";
import { date, type TaskTarget } from "./taskDetails";
import {
  bytes,
  findPlate,
  matchesMesh,
  libraryUrl,
  meshLabel,
  backupLabel,
  type SlicedFile,
  type ResliceSource,
  type ReslicePreview,
  fileDownload,
  plateNumbers,
  filename,
  isStored,
  preview,
  stagedPreview,
  label,
  target,
  type FileUse,
  type PrintFile,
  type StoredUse,
  type CachedUse,
} from "./fileLibrary";

const props = defineProps<{
  file: PrintFile;
  use: FileUse;
  query: string;
  meshFilter: string;
  alias?: string;
  manage: boolean;
  devices: Device[];
  offline: boolean;
}>();
const download = computed(() =>
  fileDownload(props.file, props.use, props.manage),
);
const emit = defineEmits<{
  detected: [];
  downloaded: [];
  resliced: [device: string, sliced: SlicedFile];
  close: [];
  task: [target: TaskTarget];
  create: [device: string, plate: number];
}>();
const stored = computed(() => props.file.uses.filter(isStored));
const archive = computed(() => {
  const sources = stored.value.filter((u) => u.kind === "archive");
  return sources.find((u) => u.device === props.use.device) ?? sources[0];
});
const plates = computed(() => {
  const options = new Map<number, StoredUse | CachedUse>();
  for (const use of props.file.uses) {
    if (use.kind === "staged") continue;
    const prev = options.get(use.plate);
    if (
      !prev ||
      (prev.kind === "queue" && use.kind === "archive") ||
      (prev.kind === use.kind &&
        use.device === props.use.device &&
        prev.device !== props.use.device)
    )
      options.set(use.plate, use);
  }
  return options;
});
const staged = computed(() => props.file.uses.find((u) => u.kind === "staged"));
const options = computed(() =>
  Array.from(new Set(props.file.uses.flatMap(plateNumbers))).sort(
    (a, b) => a - b,
  ),
);
const plate = ref(
  findPlate(props.file, props.use, props.query, props.meshFilter) ??
    plateNumbers(props.use).find((n) =>
      matchesMesh(props.file, n, props.meshFilter),
    ) ??
    plateNumbers(props.use)[0],
);
const selected = computed(() =>
  options.value.includes(plate.value) ? plate.value : options.value[0],
);
const view = computed(() => {
  if (
    props.file.snapshotOnly &&
    !props.file.cachedOriginal &&
    !props.file.cachedParts?.[selected.value]?.length
  )
    return;
  return (
    plates.value.get(selected.value) ??
    stagedPreview(props.file, selected.value)
  );
});
const spec = computed(() => {
  const info = props.file.slices?.[selected.value];
  return info && Object.keys(info).length ? info : undefined;
});
const redoing = ref<ResliceSource>();
const generated = ref<ReslicePreview>();
const displayingResult = ref(false);
const compare = ref<HTMLElement>();
function receivePreview(value?: ReslicePreview) {
  generated.value = value;
  displayingResult.value =
    !!value && !pane.value?.parentElement?.querySelector(".job.large");
}
function showResult() {
  displayingResult.value = true;
  compare.value?.scrollIntoView({ block: "start" });
}
watch(redoing, () => receivePreview());
const pane = ref<HTMLElement>();
const checking = ref(false),
  message = ref("");
const lifetime = new AbortController();
onBeforeUnmount(() => lifetime.abort());
watch(selected, () => {
  message.value = "";
  redoing.value = undefined;
});
async function inspectMesh() {
  if (checking.value || !download.value || props.offline) return;
  const number = selected.value;
  checking.value = true;
  message.value = "";
  try {
    const res = await fetch(libraryUrl(props.file.sha256, number) + "/mesh", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: "{}",
      signal: AbortSignal.any([lifetime.signal, AbortSignal.timeout(95000)]),
    });
    const data = await res.json();
    if (number !== selected.value || lifetime.signal.aborted) return;
    if (!res.ok || typeof data.hasMesh !== "boolean") throw Error();
    emit("detected");
  } catch {
    if (number === selected.value)
      message.value = "无法确认网格，请检查来源主机和原件。";
  } finally {
    checking.value = false;
  }
}
async function reslice() {
  if (
    !props.manage ||
    !download.value ||
    !props.file.mesh?.[selected.value] ||
    props.offline
  )
    return;
  redoing.value = {
    name: filename(props.use),
    plate: selected.value,
    sha256: props.file.sha256,
    slice: spec.value,
  };
  await nextTick();
  pane.value?.querySelector("select")?.focus({ preventScroll: true });
  pane.value?.scrollIntoView({ block: "nearest" });
}
const chosen = ref("");
const compatible = computed(() => {
  const model = (
    props.file.project && props.use.printer !== "STL"
      ? props.use.printer
      : spec.value?.model
  )?.replace(/^Bambu Lab /, "");
  return props.devices.filter(
    (d) =>
      d.canReprint &&
      d.meshOnline !== false &&
      (!model || d.model.replace(/^Bambu Lab /, "") === model),
  );
});
watch(
  [selected, () => compatible.value.map((d) => d.id).join(",")],
  () => {
    if (!compatible.value.some((d) => d.id === chosen.value))
      chosen.value =
        compatible.value.length === 1 ? compatible.value[0].id : "";
  },
  { immediate: true },
);
const kind = computed(() =>
  props.file.project
    ? "未切片工程"
    : props.file.snapshotOnly && !props.file.cachedOriginal
      ? "目录快照"
      : props.use.kind === "cached"
        ? props.use.device === "project"
          ? "已切片"
          : "本机缓存"
        : archive.value
          ? "已归档"
          : stored.value.length
            ? "排队中"
            : "暂存中",
);
const facts = computed<[string, string][]>(() => {
  const u = props.use;
  const rows: [string, string][] = [["来源", label(u)]];
  if (props.file.backup)
    rows.push([
      "异地副本",
      [backupLabel(props.file), ...props.file.backup.hosts].join(" · "),
    ]);
  if (props.alias) rows.push(["原文件", filename(u)]);
  if (props.file.attachment)
    return [
      ...rows,
      ["文件大小", bytes(props.file.size)],
      ["上传时间", u.at ? date(u.at) : "未知"],
    ];
  if (u.kind === "cached") {
    rows.push(
      ["文件大小", bytes(props.file.size)],
      [
        "可用内容",
        props.file.durable
          ? "完整原件 · 恢复副本"
          : props.file.cachedOriginal
            ? "完整原件"
            : props.file.cachedParts?.[selected.value]?.includes("paths")
              ? "3D 预览"
              : props.file.snapshotOnly &&
                  !props.file.cachedParts?.[selected.value]?.length
                ? "仅目录快照"
                : "缩略图",
      ],
    );
  } else if (u.kind === "staged") {
    rows.push(
      ["文件大小", bytes(props.file.size)],
      ["暂存至", date(u.expires)],
    );
  } else {
    rows.push(
      ["记录时间", u.at ? date(u.at) : "未知"],
      ["关联任务", stored.value.length + " 项"],
    );
  }
  return rows;
});
</script>
<template>
  <TaskDialog
    :class="{ 'with-slice': !!((spec && view) || redoing) }"
    kind="文件"
    :title="alias || filename(use)"
    :device="use.printer"
    :state="file.attachment ? '普通文件' : kind"
    :tone="archive ? 'ready' : stored.length ? 'queue' : 'neutral'"
    :facts="facts"
    @close="$emit('close')"
  >
    <template v-if="file.attachment">
      <FileDownload
        v-if="download"
        :href="download"
        :name="filename(use)"
        @requested="emit('downloaded')"
      />
      <StepPreview
        v-if="download && /\.(step|stp)$/i.test(filename(use))"
        :key="file.sha256"
        :url="download"
      />
    </template>
    <div v-else class="layout" :class="{ split: (spec && view) || redoing }">
      <div class="preview">
        <div
          v-if="options.length > 1 || download || (spec && view) || file.mesh"
          class="actions"
        >
          <select
            v-if="options.length > 1"
            :disabled="!!redoing || checking"
            :value="selected"
            @change="plate = Number(($event.target as HTMLSelectElement).value)"
            aria-label="预览打印盘"
          >
            <option v-for="n in options" :key="n" :value="n">
              第 {{ n }} 盘
            </option>
          </select>
          <span v-else-if="spec && view">第 {{ selected }} 盘</span>
          <span v-if="spec && view">{{ bytes(file.size) }}</span>
          <span class="geometry" :class="{ found: file.mesh?.[selected] }"
            ><Box />{{ meshLabel(file, selected) }}</span
          >
          <FileDownload
            v-if="download"
            class="original-download"
            @requested="emit('downloaded')"
            :href="download"
            :name="filename(archive ?? use)"
          />
        </div>
        <template v-if="!redoing">
          <div class="dispatch" v-if="manage && download">
            <template v-if="compatible.length">
              <select v-model="chosen" aria-label="目标打印机">
                <option disabled value="">选择打印机</option>
                <option v-for="d in compatible" :key="d.id" :value="d.id">
                  {{ d.name }}
                </option>
              </select>
              <button
                type="button"
                :disabled="!chosen || offline"
                @click="$emit('create', chosen, selected)"
              >
                {{ file.project ? "工作室切片" : "新建任务" }}
              </button>
            </template>
            <button
              v-if="!file.project && file.mesh?.[selected]"
              class="redo"
              :disabled="offline"
              @click="reslice"
            >
              <Layers3 />重新切片
            </button>
            <button
              v-else-if="file.mesh?.[selected] == null && !file.meshPending"
              class="redo"
              :disabled="offline || checking"
              @click="inspectMesh"
              title="取回原件，检查是否含可打印模型"
            >
              <LoaderCircle v-if="checking" class="spin" /><Box v-else />{{
                checking ? "检测中" : "检测网格"
              }}
            </button>
          </div>
          <p v-if="message" class="unmatched" role="alert">{{ message }}</p>
          <p v-if="use.kind === 'cached' && !download" class="staged">
            本机没有原件，来源主机连接后可下载或新建任务。
          </p>
          <p
            v-else-if="manage && download && file.mesh?.[selected] === false"
            class="unmatched"
          >
            此盘没有完整模型网格。可使用原切片，换机型或喷嘴请提供含网格的 3MF。
          </p>
          <p
            v-else-if="manage && download && !compatible.length && view"
            class="unmatched"
          >
            <template v-if="file.project"
              >暂无匹配的打印机，可下载工程或稍后再切片。</template
            ><template v-else
              >当前没有匹配此切片的打印机。{{
                file.mesh?.[selected] ? "可重新切片以更换机型。" : ""
              }}</template
            >
          </p>
        </template>
        <div
          v-else-if="generated"
          class="compare"
          ref="compare"
          role="group"
          aria-label="对照切片"
        >
          <button
            type="button"
            :aria-pressed="!displayingResult"
            @click="displayingResult = false"
          >
            原切片
          </button>
          <button
            type="button"
            :aria-pressed="displayingResult"
            @click="displayingResult = true"
          >
            新切片
          </button>
          <span v-if="displayingResult"
            >{{ generated.info.slice?.model || generated.info.printerModel
            }}{{
              generated.info.slice?.nozzles?.[0]?.diameter
                ? " · " + generated.info.slice.nozzles[0].diameter + " mm"
                : ""
            }}</span
          >
          <span v-else
            >{{ spec?.model || use.printer
            }}{{
              spec?.nozzles?.[0]?.diameter
                ? " · " + spec.nozzles[0].diameter + " mm"
                : ""
            }}</span
          >
        </div>
        <p v-else class="source-note">
          原切片 · {{ spec?.model || use.printer
          }}{{
            spec?.nozzles?.[0]?.diameter
              ? " · " + spec.nozzles[0].diameter + " mm"
              : ""
          }}
        </p>
        <JobPreview
          v-if="generated"
          v-show="displayingResult"
          :key="'output/' + generated.info.sha256"
          :base="generated"
          :layer="null"
        />
        <div v-if="file.project" class="project-cover">
          <img
            v-if="view && !/\.stl$/i.test(use.filename)"
            :key="selected"
            :src="preview(file, view) + '/cover'"
            alt=""
            @error="($event.target as HTMLImageElement).hidden = true"
          />
          <p>{{ use.printer }} · 未切片，完成切片后可查看逐层路径。</p>
        </div>
        <JobPreview
          v-else-if="view"
          v-show="!displayingResult"
          :key="preview(file, view)"
          :base="preview(file, view)"
          :queued="view.kind === 'queue' && view.record === null"
          :archived="view.kind === 'cached' || view.record != null"
          :hide-meta="
            !!spec && !!(spec.filaments || spec.grams || spec.seconds)
          "
          :layer="null"
        />
        <p class="staged" v-else-if="staged && !displayingResult">
          已识别
          {{ staged.plates.length }}
          个打印盘。本盘入队或归档后可预览。
        </p>
      </div>
      <section
        class="slice redo-pane"
        v-if="redoing && manage"
        ref="pane"
        aria-label="重新切片"
      >
        <h3><Layers3 />重新切片</h3>
        <HostSlice
          :library="redoing"
          :targets="devices"
          :offline="offline"
          @close="redoing = undefined"
          @preview="receivePreview"
          @compare="showResult"
          @resliced="(d, s) => emit('resliced', d, s)"
        />
      </section>
      <FileSlice v-else-if="spec" :info="spec" />
      <div
        v-if="stored.length && !redoing"
        class="related"
        role="group"
        aria-label="关联任务"
      >
        <h3>关联任务</h3>
        <button
          v-for="item in stored"
          :key="
            item.device +
            ':' +
            item.kind +
            ':' +
            (item.kind === 'queue' ? item.entry : item.record)
          "
          @click="$emit('task', target(item))"
          aria-haspopup="dialog"
        >
          <ListOrdered v-if="item.kind === 'queue'" class="queue" /><History
            v-else
          />
          <span class="task"
            ><b>{{ item.task || "未命名任务" }}</b
            ><span>{{ item.printer }} · 第 {{ item.plate }} 盘</span></span
          >
          <span class="when" :class="{ queue: item.kind === 'queue' }">{{
            item.kind === "queue"
              ? "排队第 " + item.position + " 项"
              : item.at
                ? date(item.at)
                : ""
          }}</span>
          <ChevronRight />
        </button>
      </div>
    </div>
    <div class="hash">
      <span
        >{{
          generated ? (displayingResult ? "新切片 · " : "原切片 · ") : ""
        }}SHA-256</span
      ><code>{{
        displayingResult ? generated?.info.sha256 : file.sha256
      }}</code>
    </div>
  </TaskDialog>
</template>
<style scoped>
.project-cover {
  text-align: center;
  color: var(--sub);
  font-size: 14px;
  padding: 20px;
}
.project-cover img {
  max-width: 100%;
  max-height: 34vh;
}
.dispatch {
  flex-wrap: wrap;
  display: flex;
  gap: 8px;
  align-items: center;
  margin: 10px 0 4px;
}
.dispatch select {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  color: var(--ink);
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 8px;
  min-height: 38px;
  font-size: 13px;
}
.dispatch button {
  min-height: 38px;
  background: var(--button);
  color: var(--button-ink);
  border-radius: 10px;
  padding: 9px 14px;
  font-weight: 600;
  font-size: 13px;
}
.dispatch .redo,
.geometry,
.redo-pane h3 {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.dispatch .redo {
  color: var(--accent);
  background: var(--accent-soft);
}
.dispatch .redo:hover {
  background: color-mix(in srgb, var(--accent) 18%, var(--card));
}
.geometry.found,
.redo-pane h3 svg {
  color: var(--accent);
}
.redo-pane h3 {
  margin: 0 0 16px;
  font-size: 16px;
}
.compare {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  font-size: 13px;
  color: var(--sub);
  margin: 8px 0 0;
  scroll-margin-top: 12px;
}
.compare button {
  min-height: 32px;
  color: inherit;
  border-radius: 8px;
  font-weight: 600;
  padding: 6px 10px;
  background: var(--panel);
}
.compare button[aria-pressed="true"] {
  background: var(--button);
  color: var(--button-ink);
}
.compare span {
  margin-inline-start: auto;
}
.source-note {
  font-weight: 600;
  color: var(--sub);
  font-size: 13px;
  margin: 8px 0 0;
}
.dispatch button:disabled {
  opacity: 0.45;
}
.task-dialog.with-slice:not(:has(.job.large)) {
  width: min(1060px, calc(100vw - 36px));
}
.layout {
  border-top: 1px solid var(--hairline);
  margin-top: 16px;
  min-width: 0;
}
.preview {
  min-width: 0;
}
.slice {
  margin-top: 15px;
  border-top: 1px solid var(--hairline);
  padding-top: 15px;
}
@container (min-width: 906px) {
  .split {
    display: grid;
    grid-template-columns: minmax(0, 1.13fr) minmax(0, 1fr);
    grid-template-rows: auto 1fr;
    column-gap: 22px;
  }
  .split .slice {
    grid-area: 1/2/3/3;
    border: 0;
    border-left: 1px solid var(--hairline);
    padding: 16px 0 0 22px;
    margin: 0;
  }
  .split .related {
    grid-area: 2/1/3/2;
    min-width: 0;
  }
}

.related,
.hash {
  margin-top: 16px;
  border-top: 1px solid var(--hairline);
}
.actions,
.related button {
  display: flex;
  align-items: center;
  gap: 8px;
}
.actions {
  font-size: 13px;
  gap: 12px;
  min-height: 34px;
  color: var(--sub);
  margin-top: 8px;
  flex-wrap: wrap;
}
.original-download {
  margin-left: auto;
}
select {
  padding: 6px 10px;
  border: 1px solid var(--field-line);
  border-radius: 9px;
  background: var(--card);
  font-size: 13px;
}
svg {
  width: 16px;
  height: 16px;
  flex-shrink: 0;
}
h3 {
  font-size: 14px;
  margin: 14px 0 4px;
  font-weight: 600;
}
.related button {
  width: 100%;
  padding: 9px 0;
  text-align: left;
  color: var(--sub);
  font-size: 12px;
  border-radius: 8px;
}
.related button:hover {
  background: var(--panel);
  color: var(--accent);
}
.task {
  min-width: 0;
  flex: 1;
}
.task b {
  display: block;
  color: var(--ink);
  font-size: 14px;
  font-weight: 550;
}
.when {
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}
.queue {
  color: var(--queue-ink);
}
.hash {
  display: flex;
  align-items: baseline;
  gap: 12px;
  color: var(--sub);
  font-size: 12px;
  padding-top: 13px;
}
.hash span {
  flex: none;
}
code {
  user-select: all;
  word-break: break-all;
}
.unmatched,
.staged {
  color: var(--sub);
  line-height: 1.8;
  margin: 14px 0 0;
}
@container (max-width:540px) {
  .dispatch {
    display: grid;
    grid-template-columns: 1fr 1fr;
  }
  .dispatch select {
    grid-column: 1/-1;
    width: 100%;
  }
  .dispatch button {
    justify-content: center;
    padding-inline: 6px;
  }
  .dispatch button:only-child {
    grid-column: 1/-1;
  }
  .actions {
    gap: 7px;
  }
}
@container (max-width:440px) {
  .related button {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    gap: 2px 9px;
  }
  .related svg {
    grid-row: 1 / 3;
  }
  .related svg:last-child {
    grid-column: 3;
  }
  .when {
    grid-row: 2;
    grid-column: 2;
  }
  .hash {
    flex-direction: column;
    gap: 4px;
  }
}
</style>
