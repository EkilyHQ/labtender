<script setup lang="ts">
import { computed, ref, watch } from "vue";
import type { Device } from "./devices";
import FileDownload from "./FileDownload.vue";
import { ChevronRight, History, ListOrdered } from "lucide-vue-next";
import FileSlice from "./FileSlice.vue";
import JobPreview from "./JobPreview.vue";
import TaskDialog from "./TaskDialog.vue";
import { date, type TaskTarget } from "./taskDetails";
import {
  bytes,
  findPlate,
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
  manage: boolean;
  devices: Device[];
  offline: boolean;
}>();
const download = computed(() =>
  fileDownload(props.file, props.use, props.manage),
);
defineEmits<{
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
  findPlate(props.file, props.use, props.query) ?? plateNumbers(props.use)[0],
);
const selected = computed(() =>
  options.value.includes(plate.value) ? plate.value : options.value[0],
);
const view = computed(
  () =>
    plates.value.get(selected.value) ??
    stagedPreview(props.file, selected.value),
);
const spec = computed(() => {
  const info = props.file.slices?.[selected.value];
  return info && Object.keys(info).length ? info : undefined;
});
const chosen = ref("");
const compatible = computed(() => {
  const model = spec.value?.model?.replace(/^Bambu Lab /, "");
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
  props.use.kind === "cached"
    ? "本机缓存"
    : archive.value
      ? "已归档"
      : stored.value.length
        ? "排队中"
        : "暂存中",
);
const facts = computed<[string, string][]>(() => {
  const u = props.use;
  const rows: [string, string][] = [["来源", label(u)]];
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
    :class="{ 'with-slice': !!(spec && view) }"
    kind="文件"
    :title="filename(use)"
    :device="use.printer"
    :state="kind"
    :tone="archive ? 'ready' : stored.length ? 'queue' : 'neutral'"
    :facts="facts"
    @close="$emit('close')"
  >
    <div class="layout" :class="{ split: spec && view }">
      <div class="preview">
        <div
          v-if="options.length > 1 || download || (spec && view)"
          class="actions"
        >
          <select
            v-if="options.length > 1"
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
          <FileDownload
            v-if="download"
            class="original-download"
            :href="download"
            :name="filename(archive ?? use)"
          />
        </div>
        <div class="dispatch" v-if="manage && download && compatible.length">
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
            新建任务
          </button>
        </div>
        <p
          v-else-if="manage && download && !compatible.length && view"
          class="unmatched"
        >
          当前没有匹配此切片的打印机。
        </p>
        <p v-else-if="use.kind === 'cached' && !download" class="staged">
          本机没有原件，来源主机连接后可下载或新建任务。
        </p>
        <JobPreview
          v-if="view"
          :key="preview(file, view)"
          :base="preview(file, view)"
          :queued="view.kind === 'queue' && view.record === null"
          :archived="view.kind === 'cached' || view.record != null"
          :hide-meta="
            !!spec && !!(spec.filaments || spec.grams || spec.seconds)
          "
          :layer="null"
        />
        <p class="staged" v-else-if="staged">
          已识别
          {{ staged.plates.length }}
          个打印盘。本盘入队或归档后可预览。
        </p>
      </div>
      <FileSlice v-if="spec" :info="spec" />
      <div
        v-if="stored.length"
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
      <span>SHA-256</span><code>{{ file.sha256 }}</code>
    </div>
  </TaskDialog>
</template>
<style scoped>
.dispatch {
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
