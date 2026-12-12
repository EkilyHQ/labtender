<script setup lang="ts">
import { nextTick, onMounted, onBeforeUnmount, ref, watch } from "vue";
import TaskDisclosure from "./TaskDisclosure.vue";
import { pauseLabel, type PauseReason } from "./devices";
import JobPreview from "./JobPreview.vue";
import {
  Archive,
  ChevronDown,
  FileBox,
  FileImage,
  Download,
} from "lucide-vue-next";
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
const expanded = ref<number | null>(null);
const archiveUrl = (id: number) => "/api/v1/print-history/" + id + "/archive";
// Keep the outgoing row mounted only for its closing animation.
const visible = ref(new Set<number>());
let selectedSummary: HTMLElement | null = null;
function toggle(id: number, event: MouseEvent) {
  if (expanded.value === id) {
    expanded.value = null;
    selectedSummary = null;
    return;
  }
  selectedSummary = event.currentTarget as HTMLElement;
  visible.value.add(id);
  expanded.value = id;
}
async function closed(id: number) {
  visible.value.delete(id);
  // Collapsing a tall preview above the selection can hide it under the header.
  await nextTick();
  if (selectedSummary?.isConnected)
    selectedSummary.scrollIntoView({ block: "nearest" });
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
    class="past task-card"
    :class="{ photo }"
  >
    <details :open="visible.has(r.id)">
      <summary
        :aria-expanded="expanded === r.id"
        @click.prevent="toggle(r.id, $event)"
      >
        <FileImage v-if="photo" class="file" /><FileBox v-else class="file" />
        <b class="name"
          ><span>{{ r.task || "未命名任务" }}</span
          ><small v-if="photo && r.format">{{
            r.format.split("/").pop()?.toUpperCase()
          }}</small></b
        >
        <span class="outcome"
          ><span class="result" :class="r.state"
            >{{ titles[r.state] || "未知"
            }}<span v-if="r.progress != null"> · {{ r.progress }}%</span></span
          >
          <time :title="r.ended ? '结束上报' : '最近记录'">{{
            date(r.ended ?? r.seen)
          }}</time></span
        >
        <ChevronDown class="arrow" />
      </summary>
      <TaskDisclosure :open="expanded === r.id" @closed="closed(r.id)">
        <div class="more">
          <div>
            {{ photo ? "创建或首次记录" : "首次记录"
            }}<b>{{ date(r.first) }}</b>
          </div>
          <div v-if="photo">
            文件格式<b>{{ r.format || "未上报" }}</b>
          </div>
          <div v-else>
            最后层数<b>{{ r.layer ?? "—" }} / {{ r.layers ?? "—" }} 层</b>
          </div>
          <template v-if="r.slice && !r.archived">
            <div>
              切片文件<b
                >{{ r.slice.filename }}
                <span class="plate">· 第 {{ r.slice.plate }} 盘</span></b
              >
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
        <div v-if="r.archived" class="archive">
          <JobPreview archived :base="archiveUrl(r.id)" :layer="r.layer">
            <template #archive="{ filename }">
              <div class="archive-bar">
                <span class="archive-name" title="切片已归档">
                  <Archive aria-label="切片已归档" />
                  <b>{{ filename || r.slice?.filename || "切片已归档" }}</b>
                </span>
                <a
                  :href="archiveUrl(r.id) + '/download'"
                  :download="r.slice?.filename || filename"
                >
                  <Download />下载原文件
                </a>
              </div>
            </template>
          </JobPreview>
        </div>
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
summary {
  border-radius: var(--panel-radius, 13px);
  display: grid;
  align-items: center;
  grid-template-columns: auto minmax(0, 1fr) auto auto;
  cursor: pointer;
  gap: 0.45rem 0.65rem;
  padding: 1rem var(--inset, 1.25rem);
  font-size: 0.875rem;
  list-style: none;
  scroll-margin-top: 6rem;
}
summary::-webkit-details-marker {
  display: none;
}
summary:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}
summary:hover {
  background: color-mix(in srgb, var(--accent) 4%, transparent);
}
details[open] summary {
  border-radius: var(--panel-radius, 13px) var(--panel-radius, 13px) 0 0;
  background: color-mix(in srgb, var(--accent) 6%, var(--card));
  box-shadow: inset 0 -1px var(--hairline, var(--line));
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
  color: var(--sub);
  background: var(--bg);
  padding: 2px 5px;
  border-radius: 4px;
}
.name,
.more b,
.archive-name b {
  overflow-wrap: anywhere;
  font-weight: 500;
}
.outcome {
  display: flex;
  align-items: center;
  gap: 0.4rem 0.75rem;
  font-size: 0.775rem;
  color: var(--sub);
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
  white-space: nowrap;
}
.FINISH {
  color: var(--positive);
  background: var(--positive-soft);
}
.FAILED {
  color: var(--danger);
  background: var(--danger-soft);
}
.photo .PAUSE {
  color: var(--alert);
}
summary svg {
  width: 18px;
  height: 18px;
  color: var(--sub);
}
details[open] summary svg {
  color: var(--accent);
}
[aria-expanded="true"] .arrow {
  transform: rotate(180deg);
}
.more {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 9.5rem), 1fr));
  padding: 0.85rem var(--inset, 1.25rem);
  gap: 0.75rem;
  font-size: 0.8rem;
  color: var(--sub);
}
.more b {
  display: block;
  margin-top: 0.2rem;
  color: var(--ink);
}
.plate {
  white-space: nowrap;
}
.more p {
  grid-column: 1/-1;
  margin: 0;
}
.archive {
  margin-inline: var(--inset, 1.25rem);
  padding-bottom: 0.85rem;
  border-top: 1px solid var(--hairline, var(--line));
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
  justify-content: space-between;
}
.archive-name {
  min-width: 0;
}
.archive-name svg {
  color: var(--sub);
}
.archive-bar a {
  flex-shrink: 0;
  color: var(--accent);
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
.empty,
.older {
  color: var(--sub);
  padding: 16px;
  text-align: center;
}
.older {
  display: block;
  width: 100%;
  color: var(--accent);
}
@container (max-width: 540px) {
  .past {
    --inset: 1rem;
  }
  summary {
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
  .more {
    grid-template-columns: minmax(0, 1fr);
    gap: 0.5rem;
  }
  .more > div {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    align-items: baseline;
    column-gap: 0.8rem;
  }
  .more b {
    grid-column: 2;
    margin: 0;
    text-align: right;
  }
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
@media (prefers-reduced-motion: no-preference) {
  .arrow {
    transition: transform 0.18s;
  }
}
</style>
