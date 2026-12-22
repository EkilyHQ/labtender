<script setup lang="ts">
import { NativeSelect } from "@/components/ui/native-select";
import { Button } from "@/components/ui/button";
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
} from "@lucide/vue";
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
  printerLabel,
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
  directoryOnly?: boolean;
}>();
const download = computed(() =>
  props.directoryOnly
    ? undefined
    : fileDownload(props.file, props.use, props.manage),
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
  if (props.directoryOnly) return;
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
      message.value = "暂时无法读取模型，请稍后重试。";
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
const needsChoice = ref(false);
const compatible = computed(() => {
  const model = (
    props.file.project && printerLabel(props.use) !== "STL"
      ? printerLabel(props.use)
      : spec.value?.model
  )?.replace(/^Bambu Lab /, "");
  return props.devices.filter(
    (d) =>
      !d.alternateOf &&
      d.canReprint &&
      d.meshOnline !== false &&
      (!model || d.model.replace(/^Bambu Lab /, "") === model),
  );
});
watch(
  [selected, () => compatible.value.map((d) => d.id).join(",")],
  () => {
    if (chosen.value && !compatible.value.some((d) => d.id === chosen.value)) {
      // Switching the target of an open dispatch form needs explicit input.
      chosen.value = "";
      needsChoice.value = true;
    }
    if (!chosen.value && !needsChoice.value && compatible.value.length === 1)
      chosen.value = compatible.value[0].id;
  },
  { immediate: true },
);
const kind = computed(() =>
  props.file.project
    ? "未切片工程"
    : props.use.kind === "cached"
      ? "已切片"
      : archive.value
        ? "已归档"
        : stored.value.length
          ? "排队中"
          : "暂存中",
);
const facts = computed<[string, string][]>(() => {
  const u = props.use;
  const rows: [string, string][] = [["来源", label(u)]];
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
        props.file.cachedOriginal
          ? "完整原件"
          : props.file.cachedParts?.[selected.value]?.includes("paths")
            ? "3D 预览"
            : props.file.snapshotOnly &&
                !props.file.cachedParts?.[selected.value]?.length
              ? "文件信息"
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
    :device="printerLabel(use)"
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
    <div
      v-else
      class="layout border-t border-t-hairline mt-4 min-w-0"
      :class="{ split: (spec && view) || redoing }"
    >
      <div class="preview">
        <div
          v-if="options.length > 1 || download || (spec && view) || file.mesh"
          class="actions text-xs gap-3 min-h-8.5 text-muted-foreground mt-2 flex-wrap"
        >
          <NativeSelect
            v-if="options.length > 1"
            :disabled="!!redoing || checking"
            :model-value="selected"
            @change="plate = Number(($event.target as HTMLSelectElement).value)"
            aria-label="预览打印盘"
          >
            <option v-for="n in options" :key="n" :value="n">
              第 {{ n }} 盘
            </option>
          </NativeSelect>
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
          <div
            class="dispatch flex-wrap flex gap-2 items-center"
            v-if="manage && download"
          >
            <template v-if="compatible.length">
              <NativeSelect
                v-model="chosen"
                aria-label="目标打印机"
                @change="needsChoice = false"
              >
                <option disabled value="">
                  {{ needsChoice ? "请重新选择打印机" : "选择打印机" }}
                </option>
                <option v-for="d in compatible" :key="d.id" :value="d.id">
                  {{ d.name }}
                </option>
              </NativeSelect>
              <Button
                class="min-h-[38px] px-3.5 text-xs"
                type="button"
                :disabled="!chosen || offline"
                @click="$emit('create', chosen, selected)"
              >
                {{ file.project ? "工作室切片" : "新建任务" }}
              </Button>
            </template>
            <Button
              variant="soft"
              v-if="!file.project && file.mesh?.[selected]"
              class="redo min-h-[38px] px-3.5 text-xs"
              :disabled="offline"
              @click="reslice"
            >
              <Layers3 />重新切片
            </Button>
            <Button
              variant="soft"
              v-else-if="file.mesh?.[selected] == null && !file.meshPending"
              class="redo min-h-[38px] px-3.5 text-xs"
              :disabled="offline || checking"
              @click="inspectMesh"
              title="取回原件，检查是否含可打印模型"
            >
              <LoaderCircle v-if="checking" class="spin" /><Box v-else />{{
                checking ? "检测中" : "检测网格"
              }}
            </Button>
          </div>
          <p v-if="message" class="unmatched" role="alert">{{ message }}</p>
          <p
            v-if="directoryOnly || (use.kind === 'cached' && !download)"
            class="staged"
          >
            暂时无法读取原件，仍可查看文件信息。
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
          class="compare mt-2 flex scroll-mt-3 items-center flex-wrap gap-1.5 text-xs text-muted-foreground"
          ref="compare"
          role="group"
          aria-label="对照切片"
        >
          <div class="segments">
            <Button
              variant="segment"
              size="sm"
              type="button"
              :aria-pressed="!displayingResult"
              @click="displayingResult = false"
            >
              原切片
            </Button>
            <Button
              variant="segment"
              size="sm"
              type="button"
              :aria-pressed="displayingResult"
              @click="displayingResult = true"
            >
              新切片
            </Button>
          </div>
          <span v-if="displayingResult"
            >{{ generated.info.slice?.model || generated.info.printerModel
            }}{{
              generated.info.slice?.nozzles?.[0]?.diameter
                ? " · " + generated.info.slice.nozzles[0].diameter + " mm"
                : ""
            }}</span
          >
          <span v-else
            >{{ spec?.model || printerLabel(use)
            }}{{
              spec?.nozzles?.[0]?.diameter
                ? " · " + spec.nozzles[0].diameter + " mm"
                : ""
            }}</span
          >
        </div>
        <p v-else class="source-note">
          原切片 · {{ spec?.model || printerLabel(use)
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
        <div
          v-if="file.project"
          class="project-cover text-center text-muted-foreground text-sm p-5"
        >
          <img
            v-if="view && !/\.stl$/i.test(use.filename)"
            :key="selected"
            :src="preview(file, view) + '/cover'"
            alt=""
            @error="($event.target as HTMLImageElement).hidden = true"
          />
          <p>{{ printerLabel(use) }} · 未切片，完成切片后可查看逐层路径。</p>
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
        class="surface slice redo-pane p-[22px] border-t border-t-hairline"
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
        class="related mt-4 border-t border-t-hairline"
        role="group"
        aria-label="关联任务"
      >
        <h3>关联任务</h3>
        <Button
          variant="ghost"
          size="inline"
          class="whitespace-normal wrap-anywhere"
          v-for="item in stored"
          :key="
            item.device +
            ':' +
            item.kind +
            ':' +
            (item.kind === 'queue' ? item.entry : item.record)
          "
          :disabled="directoryOnly"
          @click="$emit('task', target(item))"
          aria-haspopup="dialog"
        >
          <ListOrdered v-if="item.kind === 'queue'" class="queue" /><History
            v-else
          />
          <span class="task min-w-0 flex-1"
            ><b>{{ item.task || "未命名任务" }}</b
            ><span
              >{{ printerLabel(item) }} · 第 {{ item.plate }} 盘</span
            ></span
          >
          <span
            class="when tabular-nums shrink-0"
            :class="{ queue: item.kind === 'queue' }"
            >{{
              item.kind === "queue"
                ? "排队第 " + item.position + " 项"
                : item.at
                  ? date(item.at)
                  : ""
            }}</span
          >
          <ChevronRight />
        </Button>
      </div>
    </div>
    <div
      class="hash mt-4 border-t border-t-hairline flex items-baseline gap-3 text-muted-foreground text-2xs"
    >
      <span
        >{{
          generated ? (displayingResult ? "新切片 · " : "原切片 · ") : ""
        }}SHA-256</span
      ><code>{{
        displayingResult ? generated?.info.sha256 : file.sha256
      }}</code>
    </div>
    <details
      v-if="manage && file.backup"
      class="mt-3 text-xs text-muted-foreground"
    >
      <summary class="cursor-pointer">副本详情</summary>
      <p class="mt-2">
        {{ [backupLabel(file), ...file.backup.hosts].join(" · ") }}
      </p>
    </details>
  </TaskDialog>
</template>
<style scoped>
.project-cover img {
  max-width: 100%;
  max-height: 34vh;
}
.dispatch {
  margin: 10px 0 4px;
}
.dispatch select {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  color: var(--foreground);
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 8px;
  min-height: 38px;
  font-size: 13px;
}
.geometry,
.redo-pane h3 {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.geometry.found,
.redo-pane h3 svg {
  color: var(--accent-foreground);
}
.redo-pane h3 {
  margin: 0 0 16px;
  font-size: 16px;
}
.compare span {
  margin-inline-start: auto;
}
.source-note {
  font-weight: 600;
  color: var(--muted-foreground);
  font-size: 13px;
  margin: 8px 0 0;
}
.task-dialog.with-slice:not(:has(.job.large)) {
  width: min(1060px, calc(100vw - 36px));
}
.preview {
  min-width: 0;
}
.slice {
  margin-top: 15px;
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
.actions,
.related button {
  display: flex;
  align-items: center;
  gap: 8px;
}
.original-download {
  margin-left: auto;
}
select {
  padding: 6px 10px;
  border: 1px solid var(--input);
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
  color: var(--muted-foreground);
  font-size: 12px;
  border-radius: 8px;
}
.related button:hover {
  background: var(--muted);
  color: var(--accent-foreground);
}
.task b {
  display: block;
  color: var(--foreground);
  font-size: 14px;
  font-weight: 550;
}
.queue {
  color: var(--queue-ink);
}
.hash {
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
  color: var(--muted-foreground);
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
