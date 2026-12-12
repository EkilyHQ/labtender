<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, watch } from "vue";
import TaskDisclosure from "./TaskDisclosure.vue";
import { pauseLabel, type PauseReason } from "./devices";
import JobPreview from "./JobPreview.vue";
import { ChevronDown, FileBox, FileImage, Download } from "lucide-vue-next";
const props = defineProps<{
  device: string;
  active: boolean;
  photo?: boolean;
  revision?: string;
}>();
type Entry = {
  id: number;
  task: string;
  format?: string;
  state: string;
  open: boolean;
  archived?: boolean;
  first: number;
  seen: number;
  ended: number | null;
  layer: number | null;
  layers: number | null;
  progress: number | null;
  errors: string[];
  lastPause?: {
    reason: PauseReason | null;
    code: string | null;
    layer: number | null;
    at: number;
  };
  slice?: { filename: string; plate: number; grams?: number; seconds?: number };
};
const expanded = ref(new Set<number>());
const archiveUrl = (id: number) => "/api/v1/print-history/" + id + "/archive";
const visible = ref(new Set<number>());
function toggle(id: number) {
  if (expanded.value.has(id)) expanded.value.delete(id);
  else {
    visible.value.add(id);
    expanded.value.add(id);
  }
}
const titles: Record<string, string> = {
  SLICING: "切片中",
  PREPARE: "准备中",
  RUNNING: "打印中",
  PAUSE: "已暂停",
  FINISH: "已完成",
  FAILED: "失败",
  CANCELED: "已取消",
  CANCELLED: "已取消",
  OFFLINE: "待确认",
  UNKNOWN: "结果未知",
};
const fmt = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});
const date = (n: number) => fmt.format(n * 1000);
const rows = ref<Entry[]>([]),
  busy = ref(false),
  error = ref(""),
  more = ref(false);
let controller: AbortController | undefined, interval: number;
async function load(append = false) {
  controller?.abort();
  const c = (controller = new AbortController());
  busy.value = true;
  const params = new URLSearchParams({ device: props.device, limit: "10" });
  if (append && rows.value.length)
    params.set("before", String(rows.value[rows.value.length - 1].id));
  try {
    const response = await fetch("/api/v1/print-history?" + params, {
      signal: c.signal,
      cache: "no-store",
    });
    if (!response.ok) throw Error();
    const data = await response.json();
    if (c.signal.aborted) return;
    rows.value = append ? [...rows.value, ...data.items] : data.items;
    more.value = data.more;
    error.value = data.error ? "历史记录暂未保存，正在重试" : "";
  } catch {
    if (!c.signal.aborted) error.value = "暂时无法读取打印历史";
  } finally {
    if (!c.signal.aborted) busy.value = false;
  }
}
watch([() => props.active, () => props.revision], () => load());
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
  <li
    v-for="r in rows.filter((item) => !item.open || !active)"
    :key="r.id"
    class="past"
    :class="{ photo }"
  >
    <details :open="visible.has(r.id)">
      <summary
        :aria-expanded="expanded.has(r.id)"
        @click.prevent="toggle(r.id)"
      >
        <FileImage v-if="photo" class="file" /><FileBox v-else class="file" />
        <b class="name"
          >{{ r.task || "未命名任务"
          }}<small v-if="photo && r.format">{{
            r.format.split("/").pop()?.toUpperCase()
          }}</small></b
        >
        <span class="result" :class="r.state"
          >{{ titles[r.state] || "未知"
          }}<span v-if="r.progress != null"> · {{ r.progress }}%</span></span
        >
        <time>{{ date(r.ended ?? r.seen) }}</time>
        <ChevronDown class="arrow" />
      </summary>
      <TaskDisclosure :open="expanded.has(r.id)" @closed="visible.delete(r.id)">
        <div class="more">
          <div>
            {{ photo ? "创建或首次记录" : "首次记录"
            }}<b>{{ date(r.first) }}</b>
          </div>
          <div>
            {{ r.ended ? "结束上报" : "最近记录"
            }}<b>{{ date(r.ended ?? r.seen) }}</b>
          </div>
          <div v-if="photo">
            文件格式<b>{{ r.format || "未上报" }}</b>
          </div>
          <div v-else>
            最后层数<b>{{ r.layer ?? "—" }} / {{ r.layers ?? "—" }} 层</b>
          </div>
          <template v-if="r.slice && !r.archived">
            <div>
              切片文件<b>{{ r.slice.filename }} · 第 {{ r.slice.plate }} 盘</b>
            </div>
            <div v-if="r.slice.grams != null">
              切片预计用量<b>{{ r.slice.grams }} g</b>
            </div>
          </template>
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
          <p v-for="msg in r.errors" :key="msg" class="error">{{ msg }}</p>
        </div>
        <template v-if="r.archived">
          <div class="archive-bar">
            <span>切片已归档</span
            ><a
              :href="archiveUrl(r.id) + '/download'"
              :download="r.slice?.filename"
              ><Download />下载原文件</a
            >
          </div>
          <JobPreview archived :base="archiveUrl(r.id)" :layer="r.layer" />
        </template>
      </TaskDisclosure>
    </details>
  </li>
  <li v-if="error" class="empty error" role="alert">
    {{ error }} <button @click="load()">刷新</button>
  </li>
  <li v-else-if="!active && !rows.length" class="empty">
    {{ busy ? "正在读取任务…" : "暂无打印记录" }}
  </li>
  <li v-if="more">
    <button class="older" :disabled="busy" @click="load(true)">
      加载更早的任务
    </button>
  </li>
</template>
<style scoped>
.archive-bar,
.archive-bar a {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
.archive-bar {
  padding: 10px 16px;
  border-top: 1px solid var(--line);
  color: var(--sub);
  background: var(--card);
}
.archive-bar a {
  margin-left: auto;
  color: var(--green);
  font-weight: 550;
  text-decoration: none;
  min-height: 30px;
}
.archive-bar a:hover {
  text-decoration: underline;
}
.archive-bar svg {
  width: 16px;
}

li {
  border-top: 1px solid var(--line);
}
summary {
  display: grid;
  align-items: center;
  grid-template-columns: auto minmax(0, 1.3fr) minmax(130px, 1fr) 160px auto;
  cursor: pointer;
  gap: 22px;
  padding: 15px 21px;
  list-style: none;
}
summary::-webkit-details-marker {
  display: none;
}
summary:hover,
details[open] {
  background: var(--bg);
}
.name small {
  display: inline-block;
  margin-left: 8px;
  font-size: 11px;
  color: var(--sub);
  background: var(--bg);
  padding: 2px 5px;
  border-radius: 4px;
}
.name,
.more b {
  overflow-wrap: anywhere;
  font-weight: 500;
}
.more,
time {
  color: var(--sub);
  font-size: 13px;
}
time {
  text-align: right;
}
.result {
  color: var(--sub);
  font-size: 13px;
}
.FINISH {
  color: var(--green);
}
.FAILED,
.photo :is(.PAUSE, .CANCELLED, .CANCELED) {
  color: var(--alert);
}
summary svg {
  color: var(--sub);
}
.file {
  width: 21px;
  height: 21px;
}
[aria-expanded="true"] .arrow {
  transform: rotate(180deg);
}
.more {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  padding: 3px 21px 18px;
  gap: 14px;
}
.more b {
  display: block;
  margin-top: 4px;
  color: var(--ink);
}
.more p {
  grid-column: 1/-1;
  margin: 0;
}
.empty,
.older {
  color: var(--sub);
  padding: 16px;
  text-align: center;
}
.older {
  display: block;
  width: 100%;
  color: var(--green);
}
@container (max-width:670px) {
  summary {
    grid-template-columns: auto 1fr auto;
    padding: 13px 15px;
    gap: 10px;
  }
  .arrow {
    grid-area: 1/3;
  }
  time {
    grid-area: 2/2/3/4;
    font-size: 12px;
  }
  .result {
    grid-area: 2/1/3/3;
    font-size: 12px;
    justify-self: start;
  }
  .more {
    padding-inline: 15px;
  }
}
@container (max-width: 280px) {
  time {
    grid-area: 3/1/4/4;
    text-align: left;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .arrow {
    transition: transform 0.18s;
  }
}
</style>
