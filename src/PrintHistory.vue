<script setup lang="ts">
import { Button } from "@/components/ui/button";
import TimelineDot from "./TimelineDot.vue";
import { address, route } from "./mesh";
import { readViews, AccessChanged } from "./viewCache";

import { computed, onMounted, onBeforeUnmount, ref, watch } from "vue";
import { ChevronRight, FileBox, FileImage, ScanLine } from "@lucide/vue";
import HistoryTaskDialog from "./HistoryTaskDialog.vue";
import { date, title, outcome, type Entry } from "./taskDetails";
const props = defineProps<{
  picking?: boolean;
  query?: string;
  since?: number;
  device: string;
  physical?: string;
  deviceName: string;
  active: boolean;
  photo?: boolean;
  now?: number;
  revision?: string;
  showCost?: boolean;
  disconnected?: boolean;
  canReprint?: boolean;
}>();
const emit = defineEmits<{
  pick: [entry: Entry];
  current: [entry?: Entry];
  reprint: [record: number];
}>();
const selected = ref<number>();
function reprint(id: number) {
  selected.value = undefined;
  emit("reprint", id);
}
const snapshotAt = ref(0),
  refreshing = ref(false);
const rows = ref<Entry[]>([]),
  busy = ref(false),
  error = ref(""),
  more = ref(false),
  partial = ref(false),
  retryPage = ref(false);
const displayed = computed(() =>
  rows.value.filter((item) =>
    props.picking
      ? (!props.since || (item.ended ?? item.seen) >= props.since) &&
        (!props.query ||
          [item.task, item.printer]
            .join(" ")
            .toLowerCase()
            .includes(props.query.trim().toLowerCase()))
      : !item.open || (!props.active && !props.disconnected),
  ),
);
const periods = computed(() => {
  const now = props.now;
  if (now == null || props.photo) return [];
  return displayed.value.map((r) => {
    const hours = Math.floor((now - (r.ended ?? r.seen)) / 3600);
    if (hours < 1) return "最近 1 小时";
    if (hours < 12) return "最近 12 小时";
    if (hours < 24) return "最近 1 天";
    if (hours < 168) return "最近 1 周";
    return "更早";
  });
});
watch(displayed, (items) => {
  if (!items.some((r) => r.id === selected.value)) selected.value = undefined;
});
let controller: AbortController | undefined, interval: number;
let received = 0;
function readOnly(at: number) {
  snapshotAt.value = at;
  more.value = false;
  rows.value = rows.value.filter((row) => !row.open);
  emit("current");
}
async function load(append = false, force = false) {
  controller?.abort();
  const c = (controller = new AbortController());
  busy.value = true;
  retryPage.value = false;
  const params = new URLSearchParams({
    device: address(props.device).id,
    limit: String(props.physical && !append ? Math.min(100, Math.max(10, rows.value.length)) : 10),
  });
  if (append && rows.value.length)
    params.set("before", String(rows.value[rows.value.length - 1].id));
  try {
    const url = route(props.device, "/api/v1/print-history?" + params);
    for await (const {
      data,
      snapshot,
      refreshing: pending,
      remember,
    } of readViews(url, c.signal, !append && !rows.value.length, force)) {
      if (c.signal.aborted) return;
      refreshing.value = pending;
      if (pending && !snapshot && !data.items?.length) {
        if (received) readOnly(received);
        continue;
      }
      if (!Array.isArray(data.items)) throw Error();
      partial.value = !!(data.localHistory && data.partial);
      const origin = address(props.device);
      if (
        (props.physical && (!data.localHistory || data.items.some(
          (row: Entry & { physical?: string }) => row?.physical !== props.physical))) ||
        data.items.some(
          (row: Entry & { nodeId?: string }) =>
            !row ||
            ((origin.node || row.device !== undefined) &&
              row.device !== origin.id) ||
            (origin.node && row.nodeId && row.nodeId !== origin.node),
        )
      )
        throw new AccessChanged();
      // Some local history responses omit the device. Render in the requesting
      // view only and never reuse them as a device-scoped snapshot.
      if (!append && data.items.every((row: Entry) => row.device === origin.id))
        remember?.();
      const incoming = origin.node
        ? data.items.map((row: Entry) => ({ ...row, device: props.device }))
        : data.items;
      // Keep already browsed, completed entries across a transient outage.
      // A cached head must neither replace older pages nor revive live jobs.
      const stale =
        snapshot || (props.disconnected ? received || Date.now() / 1000 : 0);
      const existing =
        stale && !append
          ? rows.value.filter(
              (old) =>
                !old.open &&
                !incoming.some((row: Entry) => row.id === old.id) &&
                (!incoming.length || (data.localHistory
                  ? old.id >= 2 ** 48 && old.first <= incoming[incoming.length - 1].first
                  : old.id < incoming[incoming.length - 1].id)),
            )
          : [];
      rows.value = append
        ? [...rows.value.filter((old) => !incoming.some((row: Entry) => row.id === old.id)), ...incoming]
        : [...incoming, ...existing];
      snapshotAt.value = stale;
      if (stale) {
        readOnly(stale);
        more.value = !!data.localHistory && !!data.more;
        error.value = "";
        continue;
      }
      if (!append) received = Date.now() / 1000;
      if (!append)
        emit(
          "current",
          rows.value.find((r) => r.open),
        );
      more.value = data.more;
      const completed = rows.value.filter(
        (r) =>
          data.items.some((item: Entry) => item.id === r.id) &&
          !r.open &&
          !r.calibration &&
          r.state === "FINISH",
      );
      if (props.showCost && !props.photo && completed.length) {
        const query = new URLSearchParams({
          device: data.localHistory ? props.device : address(props.device).id,
          ids: completed.map((r) => r.id).join(","),
        });
        try {
          const reply = await fetch(
            data.localHistory
              ? "/manage/history-links/costs?" + query
              : route(props.device, "/manage/history-links/costs?" + query),
            { signal: c.signal, cache: "no-store" },
          );
          if (!reply.ok) throw Error();
          const costs = await reply.json();
          if (!c.signal.aborted)
            for (const row of completed) {
              const value = costs[row.id];
              if (Number.isFinite(value?.amount))
                row.estimatedCost =
                  (value.partial ? "部分 " : "") +
                  (value.inferred ? "推断 " : "") +
                  "约 ¥" +
                  value.amount.toFixed(2);
            }
        } catch {
          /* Older hosts can still show history. */
        }
      }
      error.value = data.error ? "历史记录暂未保存，正在重试" : "";
    }
  } catch (cause) {
    if (!c.signal.aborted) {
      if (cause instanceof AccessChanged) {
        rows.value = [];
        selected.value = undefined;
        snapshotAt.value = 0;
        partial.value = false;
        more.value = false;
        emit("current");
        received = 0;
      } else if (!append && (snapshotAt.value || received)) {
        readOnly(snapshotAt.value || received);
      }
      retryPage.value = append && !(cause instanceof AccessChanged);
      error.value =
        cause instanceof AccessChanged
          ? "无法访问这些打印记录，请核对权限。"
          : append
            ? "暂时无法读取更早的记录"
            : rows.value.length
              ? ""
              : "暂时无法读取打印历史";
    }
  } finally {
    if (!c.signal.aborted) busy.value = refreshing.value = false;
  }
}
watch(
  [() => props.active, () => props.revision, () => props.disconnected, () => props.device, () => props.physical],
  ([, , , device, physical], [, , , priorDevice, priorPhysical]) => {
    if (physical !== priorPhysical || device !== priorDevice) {
      controller?.abort();
      selected.value = undefined;
      if (physical && physical === priorPhysical) {
        rows.value = rows.value.filter(r => !r.open).map(r => ({...r, device}));
        // A path change alone does not change the catalog's cursor.
        if (rows.value.length > 10) {
          busy.value = refreshing.value = false;
          if (props.disconnected) readOnly(snapshotAt.value || received || Date.now() / 1000);
          return;
        }
      } else {
        rows.value = [];
        received = snapshotAt.value = 0;
        more.value = false;
      }
    }
    if (props.disconnected)
      readOnly(snapshotAt.value || received || Date.now() / 1000);
    load();
  },
);
onMounted(() => {
  load();
  interval = window.setInterval(() => {
    if (!busy.value && !document.hidden && rows.value.length <= 10) load();
  }, 15000);
});
onBeforeUnmount(() => {
  controller?.abort();
  clearInterval(interval);
});
</script>
<template>
  <template v-for="(r, i) in displayed" :key="r.id">
    <li v-if="periods[i] && periods[i] !== periods[i - 1]" class="period">
      <span>{{ periods[i] }}</span>
    </li>
    <li class="past task-card" :class="{ photo }">
      <TimelineDot
        v-if="!photo"
        :stamp="r.ended ?? r.seen"
        :label="r.ended ? '结束于' : '最近记录'"
      />
      <button
        type="button"
        class="history-line"
        :class="{ choice: picking }"
        :disabled="picking && (!!snapshotAt || disconnected)"
        aria-haspopup="dialog"
        @click="picking ? emit('pick', r) : (selected = r.id)"
      >
        <FileImage v-if="photo" class="file" /><ScanLine
          v-else-if="r.calibration"
          class="file"
        /><FileBox v-else class="file" />
        <b class="name wrap-anywhere font-medium"
          ><span>{{ title(r) }}</span
          ><small v-if="photo && r.format">{{
            r.format.split("/").pop()?.toUpperCase()
          }}</small></b
        >
        <span class="outcome"
          ><span
            v-if="r.estimatedCost"
            title="按已关联料卷单价和切片用量估算"
            >{{ r.estimatedCost }}</span
          ><span class="result whitespace-nowrap" :class="r.state">{{
            outcome(r)
          }}</span>
          <time v-if="photo" :title="r.ended ? '结束上报' : '最近记录'">{{
            date(r.ended ?? r.seen)
          }}</time></span
        >
        <ChevronRight class="arrow" />
      </button>
      <HistoryTaskDialog
        v-if="selected === r.id"
        :read-only="!!snapshotAt || disconnected"
        :r="r"
        :photo="photo"
        :device-name="deviceName"
        :can-reprint="canReprint && !snapshotAt && !disconnected"
        @reprint="reprint"
        @close="selected = undefined"
      />
    </li>
  </template>
  <li v-if="error" class="empty error" role="alert">
    {{ error }}
    <Button variant="link" size="inline" @click="load(retryPage, true)"
      >刷新</Button
    >
  </li>
  <li v-else-if="partial" class="empty" role="status">部分历史记录尚未取得</li>
  <li v-else-if="!active && !displayed.length && !refreshing" class="empty">
    {{ busy ? "正在读取任务…" : "暂无打印记录" }}
  </li>
  <li v-if="more && !retryPage">
    <Button
      variant="link"
      size="inline"
      class="older"
      :disabled="busy"
      @click="load(true)"
    >
      加载更早的任务
    </Button>
  </li>
</template>
<style scoped>
.history-line {
  width: 100%;
  border-radius: var(--panel-radius, 13px);
  display: grid;
  align-items: center;
  grid-template-columns: auto minmax(0, 1fr) auto auto;
  cursor: pointer;
  gap: 0.45rem 0.65rem;
  padding: 1rem var(--inset, 1.25rem);
  font-size: 0.875rem;
  scroll-margin-top: 6rem;
}
.history-line:focus-visible {
  outline: 2px solid var(--accent-foreground);
  outline-offset: -2px;
}
.history-line:disabled {
  cursor: default;
}
.history-line:enabled:hover {
  background: color-mix(in srgb, var(--accent-foreground) 4%, transparent);
}
.photo .name {
  display: flex;
  align-items: center;
  gap: 8px;
  justify-content: space-between;
}
.name small {
  display: inline-block;
  flex: none;
  text-align: center;
  min-width: 44px;
  max-width: 7em;
  overflow-wrap: anywhere;
  font-size: 11px;
  color: var(--muted-foreground);
  background: var(--background);
  padding: 2px 5px;
  border-radius: 4px;
}
.outcome {
  display: flex;
  align-items: center;
  gap: 0.4rem 0.75rem;
  font-size: 0.775rem;
  color: var(--muted-foreground);
}
.photo .outcome {
  min-width: 12rem;
  justify-content: space-between;
}
.result {
  border-radius: 1rem;
  padding: 0.16rem 0.55rem;
  background: color-mix(in srgb, currentColor 10%, var(--card));
  font-weight: 550;
}
.FINISH {
  color: var(--success);
  background: var(--success-soft);
}
.FAILED {
  color: var(--destructive);
  background: var(--destructive-soft);
}
.photo .PAUSE {
  color: var(--warning);
}
.history-line svg {
  width: 18px;
  height: 18px;
  color: var(--muted-foreground);
}
.empty,
.older {
  color: var(--muted-foreground);
  padding: 16px;
  text-align: center;
}
.older {
  display: block;
  width: 100%;
  color: var(--accent-foreground);
}
@container (max-width: 540px) {
  .past {
    --inset: 1rem;
  }
  .history-line {
    grid-template-columns: auto minmax(0, 1fr) auto;
    padding-block: 0.8rem;
  }
  .photo .outcome {
    min-width: 0;
  }
  .arrow {
    grid-area: 1/3;
  }
  .outcome {
    grid-area: 2/1/3/-1;
    justify-content: space-between;
    flex-wrap: wrap;
  }
}
</style>
