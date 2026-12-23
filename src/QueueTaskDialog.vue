<script setup lang="ts">
import { computed, shallowRef } from "vue";
import { ChevronDown, ListOrdered, SlidersHorizontal } from "@lucide/vue";
import { type Device, type QueueItem, duration } from "./devices";
import { nozzleSummary, temperature, type SliceInfo } from "./fileLibrary";
import { queueUrl, queueDownload, taskAsset } from "./taskDetails";
import FileSlice from "./FileSlice.vue";
import JobPreview from "./JobPreview.vue";
import TaskDialog from "./TaskDialog.vue";
const props = defineProps<{
  device: Device;
  manage: boolean;
  detail: QueueItem;
  position: number;
  count: number;
}>();
defineEmits<{ close: [] }>();
const slice = shallowRef<SliceInfo>();
const source = computed(() => props.detail.sourceDevice ?? props.device.printQueue?.owner ?? props.device.id);
const entry = computed(() => props.detail.sourceEntry ?? props.detail.id);
const asset = computed(() => props.detail.studioAsset || props.device.studioPlan && props.device.printQueue?.planId
  ? taskAsset(props.detail.taskId) : undefined);
function loaded(info: { plate: number; slice?: SliceInfo }) {
  slice.value =
    info.plate === props.detail.plate &&
    info.slice &&
    Object.keys(info.slice).length
      ? info.slice
      : undefined;
}
function showDetails(event: Event) {
  const panel = event.currentTarget as HTMLDetailsElement;
  if (panel.open) panel.scrollIntoView({ block: "start" });
}
function nozzles({ nozzles = [] }: SliceInfo) {
  const [first, second] = nozzles;
  if (
    nozzles.length === 2 &&
    first.diameter &&
    second.diameter &&
    first.diameter !== second.diameter &&
    first.material === second.material
  ) {
    return [first.diameter + " / " + second.diameter + " mm", first.material]
      .filter(Boolean)
      .join(" · ");
  }
  return nozzleSummary(nozzles) || "未记录";
}
function temperatures(s: SliceInfo, bed: boolean) {
  const values = new Set(
    s.filaments?.map((f) =>
      bed
        ? temperature("", f.bedTemperature, f.firstBedTemperature)
        : temperature("", f.nozzleTemperature, f.firstNozzleTemperature),
    ),
  );
  return values.size > 1
    ? "见耗材明细"
    : values.values().next().value || "未记录";
}
const facts = computed(() => {
  const { detail, position, count } = props;
  const rows: [string, string][] = [
    ["队列位置", "第 " + (position + 1) + " / " + count + " 项"],
    [
      "预计耗时",
      detail.seconds ? duration(Math.ceil(detail.seconds / 60)) : "耗时未知",
    ],
    ["打印盘", "第 " + detail.plate + " 盘"],
    ["任务来源", asset.value ? "工作室任务" : detail.record != null ? "历史重打" :
      detail.sourceDevice || props.device.meshNode ? "上传文件" : "本地上传"],
  ];
  const s = slice.value;
  if (s) {
    rows.push(
      ["切片喷嘴", nozzles(s)],
      ["打印板", s.bed || "未记录"],
      ["喷嘴温度", temperatures(s, false)],
      ["热床温度", temperatures(s, true)],
    );
  }
  return rows;
});
</script>
<template>
  <TaskDialog
    kind="排队任务"
    :title="detail.task || '未命名任务'"
    :device="device.name"
    :state="detail.review ? '开印状态待核对' : '排队中'"
    :tone="detail.review ? 'offline' : 'queue'"
    :icon="ListOrdered"
    :facts="facts"
    @close="$emit('close')"
  >
    <JobPreview
      queued
      :base="asset ?? queueUrl(source, { id: entry, record: detail.record })"
      :download="
        manage || detail.record != null
          ? asset ? asset + '/download' : queueDownload(source, entry, detail.record)
          : undefined
      "
      :layer="null"
      @loaded="loaded"
    />
    <details v-if="slice" class="settings" @toggle="showDetails">
      <summary>
        <SlidersHorizontal aria-hidden="true" />切片明细
        <span>{{
          [
            slice.model,
            slice.layerHeight && "层高 " + slice.layerHeight + " mm",
            slice.layers && slice.layers + " 层",
          ]
            .filter(Boolean)
            .join(" · ")
        }}</span>
        <ChevronDown aria-hidden="true" />
      </summary>
      <FileSlice :info="slice" embedded />
    </details>
  </TaskDialog>
</template>
<style scoped>
.settings {
  margin-top: 14px;
  border-top: 1px solid var(--hairline);
}
summary {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  padding-top: 14px;
  font-weight: 600;
  list-style: none;
}
summary::-webkit-details-marker {
  display: none;
}
summary span {
  flex: 1;
  min-width: 0;
  text-align: right;
  font-size: 12px;
  font-weight: 450;
  color: var(--muted-foreground);
}
summary svg {
  flex: none;
  width: 16px;
  height: 16px;
  color: var(--accent-foreground);
}
.settings[open] > summary {
  padding-bottom: 14px;
}
.settings[open] > summary svg:last-child {
  transform: rotate(180deg);
}
</style>
