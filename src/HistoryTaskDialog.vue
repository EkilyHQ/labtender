<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { ref } from "vue";
import { Archive, FileImage, ScanLine, Download, Printer } from "@lucide/vue";
import TaskDialog from "./TaskDialog.vue";
import SupplyRecord from "./SupplyRecord.vue";
import JobPreview from "./JobPreview.vue";
import { cameraWarning, pauseLabel } from "./devices";
import { archiveUrl, date, title, outcome, type Entry } from "./taskDetails";
const filename = ref<string>();
const props = defineProps<{
  r: Entry;
  deviceName: string;
  photo?: boolean;
  readOnly?: boolean;
  canReprint?: boolean;
}>();
defineEmits<{ close: []; reprint: [record: number] }>();
function facts(r: Entry) {
  const result: [string, string][] = [
    [props.photo ? "创建或首次记录" : "首次记录", date(r.first)],
    [r.ended ? "结束上报" : "最近记录", date(r.ended ?? r.seen)],
  ];
  if (props.photo) result.push(["文件格式", r.format || "未上报"]);
  else if (!r.calibration)
    result.push([
      "最后层数",
      (r.layer ?? "—") + " / " + (r.layers ?? "—") + " 层",
    ]);
  if (r.estimatedCost) result.push(["耗材成本估算", r.estimatedCost]);
  if (r.slice && (!r.archived || props.readOnly)) {
    result.push([
      "切片文件",
      r.slice.filename + " · 第 " + r.slice.plate + " 盘",
    ]);
    if (r.slice.grams != null)
      result.push(["切片预计用量", r.slice.grams + " g"]);
  }
  return result;
}
</script>
<template>
  <TaskDialog
    :kind="r.open ? '当前任务' : '历史任务'"
    :device="deviceName"
    :title="title(r)"
    :state="outcome(r)"
    :icon="photo ? FileImage : r.calibration ? ScanLine : undefined"
    :tone="
      r.state === 'FINISH'
        ? 'ready'
        : r.state === 'FAILED'
          ? 'fault'
          : 'neutral'
    "
    :facts="facts(r)"
    @close="$emit('close')"
  >
    <div
      class="more text-xs text-muted-foreground"
      v-if="r.lastPause || r.errors?.length"
    >
      <div
        v-if="r.lastPause"
        class="last-pause"
        :title="r.lastPause.code ?? undefined"
      >
        最近暂停<b>{{ date(r.lastPause.at) }}</b>
        <b
          >{{
            r.lastPause.reason && r.lastPause.reason !== "requested"
              ? pauseLabel(r.lastPause.reason)
              : "暂停"
          }}<template v-if="r.lastPause.layer != null">
            · 第 {{ r.lastPause.layer }} 层</template
          ></b
        >
      </div>
      <p
        v-for="msg in r.errors"
        :key="msg"
        class="error"
        :data-tone="cameraWarning(msg) ? 'warning' : undefined"
      >
        {{ msg }}
      </p>
    </div>
    <SupplyRecord
      v-if="(!readOnly && canReprint || r.id >= 2 ** 48) && !photo && !r.calibration"
      :read-only="readOnly"
      :key="r.device + '/' + r.id"
      :record="r.id"
      :device="r.device"
    />
    <div
      v-if="r.archived && (!readOnly || r.id >= 2 ** 48)"
      class="archive mt-4 border-t border-t-hairline"
    >
      <div class="archive-bar justify-between">
        <span class="archive-name min-w-0 flex-1" title="切片已归档">
          <Archive aria-label="切片已归档" />
          <b>{{ filename || r.slice?.filename || "切片已归档" }}</b>
        </span>
        <a
          :href="archiveUrl(r.id, r.device) + '/download'"
          :download="r.slice?.filename || filename"
        >
          <Download />下载原文件
        </a>
        <Button
          variant="soft"
          v-if="!readOnly && canReprint && !photo && !r.open"
          class="reprint"
          aria-haspopup="dialog"
          @click="$emit('reprint', r.id)"
        >
          <Printer />重新打印
        </Button>
      </div>
    </div>
    <template v-if="r.archived && (!readOnly || r.id >= 2 ** 48)" #preview>
      <JobPreview
        archived
        :base="archiveUrl(r.id, r.device)"
        :layer="r.layer"
        @loaded="filename = $event.filename"
      />
    </template>
  </TaskDialog>
</template>
<style scoped>
.more b,
.archive-name b {
  overflow-wrap: anywhere;
  font-weight: 500;
}
.last-pause {
  margin-top: 14px;
  display: flex;
  gap: 4px 12px;
  flex-wrap: wrap;
}
.last-pause b {
  color: var(--foreground);
}
.more p {
  margin: 12px 0 0;
}
.archive-bar,
.archive-name,
.archive-bar a {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  font-size: 0.8125rem;
}
.archive-bar {
  padding-top: 0.55rem;
}
.archive-name b {
  min-width: 0;
  overflow-wrap: anywhere;
}
.reprint {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  gap: 0.375rem;
  min-height: 2.25rem;
  padding-inline: 0.75rem;
  margin-left: 0.4rem;
  font-weight: 600;
  border-radius: 10px;
  color: var(--accent-foreground);
  background: var(--accent);
}
.reprint:hover {
  background: color-mix(in srgb, var(--accent-foreground) 9%, var(--accent));
}
@container (max-width: 485px) {
  .archive-bar:has(.reprint) {
    flex-wrap: wrap;
    gap: 0.4rem;
  }
  .archive-bar:has(.reprint) .archive-name {
    flex: 1 0 100%;
  }
  .archive-bar:has(.reprint) a {
    margin-left: auto;
    min-height: 2.625rem;
  }
  .reprint {
    min-height: 2.625rem;
  }
}
.archive-name svg {
  color: var(--muted-foreground);
}
.archive-bar a {
  flex-shrink: 0;
  color: var(--accent-foreground);
  font-weight: 550;
  text-decoration: none;
  min-height: 2rem;
}
.archive-bar a:hover {
  text-decoration: underline;
}
.archive-bar svg {
  width: 1rem;
  height: 1rem;
  flex-shrink: 0;
}
@container (max-width: 370px) {
  .archive-bar {
    flex-wrap: wrap;
    gap: 0;
  }
  .archive-bar a {
    margin-left: auto;
  }
}
@media (min-width: 960px) {
  .last-pause {
    border-top: 1px solid var(--hairline);
    padding-top: 16px;
    display: grid;
    grid-template-columns: auto 1fr;
    text-align: right;
  }
  .last-pause b:last-child {
    grid-column: 2;
  }
  .archive-bar {
    flex-wrap: wrap;
    gap: 12px;
    padding-top: 16px;
  }
  .archive-name {
    flex-basis: 100%;
  }
}
</style>
