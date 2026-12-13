<script setup lang="ts">
import { computed, ref } from "vue";
import { Download, ChevronRight, History, ListOrdered } from "lucide-vue-next";
import FileSlice from "./FileSlice.vue";
import JobPreview from "./JobPreview.vue";
import TaskDialog from "./TaskDialog.vue";
import { date, archiveUrl, type TaskTarget } from "./taskDetails";
import {
  bytes,
  findPlate,
  plateNumbers,
  filename,
  isStored,
  preview,
  label,
  target,
  type FileUse,
  type PrintFile,
  type StoredUse,
} from "./fileLibrary";

const props = defineProps<{ file: PrintFile; use: FileUse; query: string }>();
defineEmits<{ close: []; task: [target: TaskTarget] }>();
const stored = computed(() => props.file.uses.filter(isStored));
const archive = computed(() => stored.value.find((u) => u.kind === "archive"));
const plates = computed(() => {
  const options = new Map<number, StoredUse>();
  for (const use of stored.value) {
    const prev = options.get(use.plate);
    if (!prev || (prev.kind === "queue" && use.kind === "archive"))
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
const view = computed(() => plates.value.get(selected.value));
const spec = computed(() => {
  const info = props.file.slices?.[selected.value];
  return info && Object.keys(info).length ? info : undefined;
});
const kind = computed(() =>
  archive.value ? "已归档" : stored.value.length ? "排队中" : "暂存中",
);
const facts = computed<[string, string][]>(() => {
  const u = props.use;
  const rows: [string, string][] = [["来源", label(u)]];
  if (u.kind === "staged") {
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
          v-if="options.length > 1 || archive || (spec && view)"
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
          <a
            v-if="archive"
            :href="archiveUrl(archive.record) + '/download'"
            :download="filename(archive)"
            ><Download aria-hidden="true" />下载原文件</a
          >
        </div>
        <JobPreview
          v-if="view"
          :key="preview(view)"
          :base="preview(view)"
          :queued="view.kind === 'queue' && view.record === null"
          :archived="view.record != null"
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
            item.kind === 'queue' ? item.device + ':' + item.entry : item.record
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
.actions a,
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
.actions a {
  margin-left: auto;
  text-decoration: none;
  color: var(--accent);
  min-height: 34px;
  font-size: 13px;
  font-weight: 600;
}
.actions a:hover {
  text-decoration: underline;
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
