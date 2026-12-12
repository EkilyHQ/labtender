<script setup lang="ts">
import { computed, ref, watch, onMounted, onBeforeUnmount } from "vue";
import {
  Search,
  Spool,
  CassetteTape,
  ChevronDown,
  RefreshCw,
} from "lucide-vue-next";
defineProps<{ offline: boolean }>();
type Supply = {
  id: string;
  kind?: "ribbon";
  name: string;
  type: string;
  profile?: string | null;
  color?: string | null;
  identified?: boolean;
  device: string;
  model: string;
  slot: string;
  loaded: boolean;
  lastSeen: number;
  firstSeen: number;
  remaining: number | null;
  remainingSupported: boolean;
  remainingAt: number | null;
  remainingSource?: string;
};
const collapsed = ref(new Set<string>());
function toggle(name: string) {
  if (collapsed.value.has(name)) collapsed.value.delete(name);
  else collapsed.value.add(name);
}
const rolls = ref<Supply[]>([]),
  ribbons = ref<Supply[]>([]);
const rows = computed(() => [...rolls.value, ...ribbons.value]);
const query = ref(""),
  filter = ref("全部"),
  error = ref(""),
  loading = ref(false),
  ready = ref(false);
let timer: number;
const ctrl = new AbortController();
async function load() {
  if (loading.value) return;
  loading.value = true;
  try {
    const r = await fetch("/api/v1/materials", {
      signal: ctrl.signal,
      cache: "no-store",
    });
    if (!r.ok) throw Error();
    const data = await r.json();
    rolls.value = data.items;
    ribbons.value = data.ribbons ?? [];
    ready.value = true;
    error.value = data.error || "";
  } catch {
    error.value = "暂时无法更新耗材记录";
  } finally {
    loading.value = false;
  }
}
onMounted(() => {
  load();
  timer = window.setInterval(() => {
    if (!document.hidden) load();
  }, 10000);
});
onBeforeUnmount(() => {
  clearInterval(timer);
  ctrl.abort();
});
const format = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});
const time = (t: number) => format.format(t * 1000);
const category = ref("");
const filters = ["全部", "3D 打印机", "照片打印机"];
const selectedRows = computed(() =>
  filter.value === "3D 打印机"
    ? rolls.value
    : filter.value === "照片打印机"
      ? ribbons.value
      : rows.value,
);
const types = computed(() =>
  Array.from(new Set(selectedRows.value.map((r) => r.type))).sort(),
);
watch(types, (options) => {
  if (category.value && !options.includes(category.value)) category.value = "";
});
const visible = computed(() =>
  selectedRows.value
    .filter((r) => {
      if (category.value && r.type !== category.value) return false;
      return [
        r.name,
        r.type,
        r.profile,
        r.color && "#" + r.color,
        r.model,
        r.device,
        r.slot,
      ]
        .join(" ")
        .toLowerCase()
        .includes(query.value.trim().toLowerCase());
    })
    .sort(
      (a, b) =>
        Number(b.loaded) - Number(a.loaded) ||
        (a.loaded
          ? a.device.localeCompare(b.device) || a.slot.localeCompare(b.slot)
          : b.lastSeen - a.lastSeen) ||
        a.id.localeCompare(b.id),
    ),
);
const groups = computed(() => {
  const map = new Map<string, Supply[]>();
  for (const row of visible.value) {
    const name =
      row.kind === "ribbon"
        ? "照片打印机色带"
        : row.name.toUpperCase().startsWith(row.type.toUpperCase())
          ? row.name
          : row.type + " · " + row.name;
    if (!map.has(name)) map.set(name, []);
    map.get(name)!.push(row);
  }
  return Array.from(map.entries()).sort(
    ([a], [b]) =>
      Number(a === "照片打印机色带") - Number(b === "照片打印机色带") ||
      a.localeCompare(b),
  );
});
</script>
<template>
  <div class="row title">
    <h1>耗材库</h1>
    <span class="muted" v-if="ready"
      >线材 {{ rolls.length }} 条 · 色带 {{ ribbons.length }} 台</span
    >
    <button
      class="icon push"
      aria-label="刷新耗材"
      :disabled="loading"
      @click="load"
    >
      <RefreshCw :class="{ spin: loading }" />
    </button>
  </div>
  <div class="toolbar">
    <div class="filters" role="group" aria-label="按打印机类型筛选耗材">
      <button
        v-for="name in filters"
        :key="name"
        :aria-pressed="filter === name"
        @click="filter = name"
      >
        {{ name }}
      </button>
    </div>
    <div class="pickers">
      <div class="material-select">
        <select aria-label="耗材类型" v-model="category">
          <option value="">全部材料</option>
          <option v-for="type in types" :key="type">{{ type }}</option></select
        ><ChevronDown aria-hidden="true" />
      </div>
      <label
        ><Search /><input
          type="search"
          placeholder="搜索材料、色号或设备"
          aria-label="搜索耗材"
          v-model="query"
      /></label>
    </div>
  </div>
  <p v-if="error || offline" role="alert" class="error">
    {{ error || "看板连接中断，以下为上次读取结果" }}
  </p>
  <section class="library">
    <div v-if="!ready && !error" role="status" class="empty">正在读取耗材…</div>
    <template v-else-if="visible.length">
      <div class="columns headings">
        <span>耗材</span><span>最近位置</span><span>余量</span
        ><span>最近识别</span>
      </div>
      <div v-for="([name, items], index) in groups" :key="name">
        <button
          class="toggle-group"
          :aria-expanded="!collapsed.has(name)"
          :aria-controls="'supplies-' + index"
          @click="toggle(name)"
        >
          <ChevronDown /><b>{{ name }}</b
          ><span
            >{{ items.length }}
            {{ items[0].kind === "ribbon" ? "台" : "条" }}</span
          >
        </button>
        <div
          class="fold"
          :id="'supplies-' + index"
          :inert="collapsed.has(name)"
        >
          <div class="contents">
            <div v-for="r in items" :key="r.id" class="columns supply">
              <div class="material">
                <div
                  class="sample"
                  :style="r.color ? { '--spool': '#' + r.color } : {}"
                >
                  <CassetteTape v-if="r.kind === 'ribbon'" /><Spool
                    v-else-if="!r.color"
                  /><span v-else />
                </div>
                <div>
                  <b>{{ r.kind === "ribbon" ? "色带" : r.name }}</b>
                  <div class="note" v-if="r.kind === 'ribbon'">
                    {{ r.model }}
                  </div>
                  <div v-else class="note">
                    {{
                      [r.color && "#" + r.color, r.profile]
                        .filter(Boolean)
                        .join(" · ") || "颜色未知"
                    }}
                  </div>
                </div>
              </div>
              <div>
                <div class="source">
                  <i :class="{ past: !r.loaded }" />{{ r.device }}
                </div>
                <div class="note">
                  {{ r.slot }} ·
                  {{
                    !r.loaded
                      ? "历史"
                      : r.slot.startsWith("外置")
                        ? "已配置"
                        : "当前"
                  }}{{ !r.kind && !r.identified ? " · 无标签" : "" }}
                </div>
              </div>
              <div class="estimate">
                <template v-if="r.remaining !== null && r.remainingAt">
                  <div class="gauge">
                    <b
                      >{{ r.kind === "ribbon" ? "" : "约 "
                      }}{{ r.remaining }}%</b
                    >
                    <div class="track">
                      <div :style="{ width: r.remaining + '%' }" />
                    </div>
                  </div>
                  <div class="note">
                    {{
                      r.kind === "ribbon"
                        ? r.loaded
                          ? "设备上报"
                          : "上次上报"
                        : r.remainingAt < r.lastSeen
                          ? "上次估算"
                          : "更新"
                    }}
                    {{ time(r.remainingAt) }}
                  </div>
                  <div
                    v-if="r.remainingSource && r.remainingSource !== r.device"
                    class="note"
                  >
                    来自 {{ r.remainingSource }}
                  </div>
                </template>
                <template v-else
                  ><span class="muted">余量未知</span>
                  <div class="note">
                    {{ !r.remainingSupported ? "不支持读取" : "没有可靠估算" }}
                  </div></template
                >
              </div>
              <div class="seen">
                <span>{{ time(r.lastSeen) }}</span>
                <div class="note">首次 {{ time(r.firstSeen) }}</div>
              </div>
            </div>
          </div>
        </div>
      </div></template
    >
    <div v-else-if="ready" class="empty">
      {{ rows.length ? "没有符合条件的耗材" : "尚未识别到耗材" }}
    </div>
  </section>
  <p class="note explanation">
    色带按设备记录，不推算相纸张数。有标签的线材按卷记录，无标签的按设备、槽位和规格归类。历史记录表示当前未识别到，余量以标注的更新时间为准。
  </p>
</template>
<style scoped>
.toolbar,
.filters,
label,
.material,
.source,
.gauge,
.sample {
  display: flex;
  align-items: center;
}
.toolbar {
  margin-bottom: 15px;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.filters {
  gap: 3px;
  padding: 4px;
  border-radius: 12px;
  background: color-mix(in srgb, var(--line) 62%, var(--bg));
}
.filters button {
  padding: 7px 15px;
  border-radius: 8px;
  color: var(--sub);
  font-size: 14px;
  white-space: nowrap;
}
.filters button:hover {
  background: var(--card);
}
.filters button[aria-pressed="true"] {
  font-weight: 600;
  background: var(--card);
  box-shadow: var(--selection-shadow);
  color: var(--accent);
}
label {
  padding: 0 12px;
  gap: 8px;
  border-radius: 10px;
  border: 1px solid var(--field-line);
  color: var(--sub);
  background: var(--card);
}
label:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 16%, transparent);
}
label input:focus-visible {
  outline: 0;
}
input {
  min-width: 0;
  width: 210px;
  padding: 9px 0;
  border: none;
  background: transparent;
  color: var(--ink);
}
.library {
  padding: 0;
  overflow: hidden;
  container-type: inline-size;
}
.columns {
  display: grid;
  grid-template-columns: 1.15fr 1fr 1.2fr 1fr;
  gap: 16px;
  padding: 16px 22px;
  align-items: center;
  overflow-wrap: anywhere;
}
.headings {
  font-size: 13px;
  color: var(--sub);
  padding-block: 14px;
  font-weight: 580;
}
.supply {
  border-top: 1px solid var(--line);
}
.supply:hover {
  background: var(--panel);
}
.material {
  gap: 12px;
}
.sample {
  width: 40px;
  height: 40px;
  border-radius: 50%;
  background: var(--bg);
  color: var(--sub);
  flex: none;
  justify-content: center;
}
.sample span {
  border-radius: 50%;
  width: 100%;
  height: 100%;
  background:
    radial-gradient(ellipse at 40% 12%, #ffffff47, transparent 65%),
    var(--spool);
  border: 1px solid #77809044;
  display: grid;
  place-items: center;
  box-shadow: inset 0 -3px 4px #0b163b20;
}
.sample span:after {
  content: "";
  width: 30%;
  height: 30%;
  border-radius: 50%;
  background: var(--card);
  border: 1px solid #6d819744;
  box-shadow:
    0 0 0 3px #ffffff38,
    0 0 0 4px #0000000d,
    0 0 0 6px #ffffff1c;
}
.note {
  font-size: 12px;
  color: var(--sub);
  margin-top: 4px;
}
.source {
  gap: 7px;
}
.past {
  background: var(--sub);
}
.gauge {
  gap: 10px;
}
.gauge b {
  font-size: 15px;
  min-width: 62px;
  font-weight: 630;
}
.track {
  flex: 1;
  max-width: 110px;
  margin: 0;
  height: 6px;
}
.seen {
  font-size: 13px;
}
.empty {
  text-align: center;
  padding: 44px 12px;
  color: var(--sub);
}
.explanation {
  margin-top: 14px;
}
@container (max-width:880px) {
  .columns {
    padding: 14px 15px;
    gap: 10px;
    grid-template-columns: 1.2fr 1fr 1fr 1fr;
    font-size: 13px;
  }
  .sample {
    width: 32px;
    height: 32px;
  }
}
@container (max-width:710px) {
  .headings {
    display: none;
  }
  .columns.supply {
    grid-template-columns: 1fr 1fr;
    align-items: start;
    gap: 13px;
    padding: 16px;
  }
  .headings + .supply {
    border: 0;
  }
  .material {
    gap: 8px;
  }
  .sample {
    width: 27px;
    height: 27px;
  }
  .seen > span:before {
    content: "最近识别 ";
    color: var(--sub);
  }
  .note,
  .seen {
    font-size: 12px;
  }
}
@media (max-width: 600px) {
  label,
  input {
    width: 100%;
    font-size: 16px;
  }
  .filters {
    width: 100%;
  }
  .filters button {
    flex: 1 0 auto;
    padding: 8px 5px;
    text-align: center;
  }
}
.toggle-group {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 11px 20px;
  cursor: pointer;
  background: color-mix(in srgb, var(--accent-soft) 60%, var(--card));
  color: var(--accent);
  border-top: 1px solid var(--line);
}

.toggle-group:hover {
  background: var(--accent-soft);
}
.toggle-group span {
  font-size: 12px;
  color: var(--sub);
}
.toggle-group svg {
  width: 16px;
  height: 16px;
}
.toggle-group[aria-expanded="false"] svg {
  transform: rotate(-90deg);
}
.fold {
  overflow: hidden;
  display: grid;
  grid-template-rows: 1fr;
}
.contents {
  min-height: 0;
}
.fold[inert] {
  grid-template-rows: 0fr;
  opacity: 0;
  visibility: hidden;
}
@media (prefers-reduced-motion: no-preference) {
  .fold {
    transition:
      grid-template-rows 240ms cubic-bezier(0.32, 0, 0.2, 1),
      opacity 180ms,
      visibility 240ms;
  }
  .toggle-group svg {
    transition: transform 0.24s;
  }
}
.pickers {
  display: flex;
  gap: 10px;
  min-width: 0;
}
.material-select {
  position: relative;
  display: flex;
  min-width: 0;
  flex: none;
  width: clamp(120px, 11vw, 155px);
}
.material-select svg {
  position: absolute;
  right: 11px;
  top: 50%;
  transform: translateY(-50%);
  width: 16px;
  height: 16px;
  pointer-events: none;
  color: var(--sub);
}
select {
  appearance: none;
  -webkit-appearance: none;
  width: 100%;
  text-overflow: ellipsis;
  font: inherit;
  padding: 8px 33px 8px 12px;
  background: var(--card);
  border: 1px solid var(--field-line);
  border-radius: 10px;
  color: var(--ink);
  max-width: 155px;
}
@media (max-width: 740px) {
  .pickers {
    width: 100%;
    gap: 6px;
  }
  label {
    min-width: 0;
    flex: 1;
    padding: 0 8px;
  }
  .material-select {
    width: clamp(98px, 35%, 145px);
  }
  .material-select svg {
    right: 7px;
  }
  select {
    padding: 6px 24px 6px 8px;
  }
  .toggle-group {
    padding-inline: 13px;
  }
}
</style>
