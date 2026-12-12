<script setup lang="ts">
import { computed, ref, onMounted, onBeforeUnmount } from "vue";
import { Search, Spool, ChevronDown, RefreshCw } from "lucide-vue-next";
defineProps<{ offline: boolean }>();
type Supply = {
  id: string;
  name: string;
  type: string;
  profile: string | null;
  color: string | null;
  identified: boolean;
  device: string;
  model: string;
  slot: string;
  loaded: boolean;
  lastSeen: number;
  firstSeen: number;
  remaining: number | null;
  remainingAt: number | null;
  remainingSource?: string;
};
const rows = ref<Supply[]>([]),
  query = ref(""),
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
    rows.value = data.items;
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
const types = computed(() =>
  Array.from(new Set(rows.value.map((r) => r.type))).sort(),
);
const filters = ["全部", "当前", "历史", "有估算"];
const visible = computed(() =>
  rows.value
    .filter((r) => {
      if (
        (category.value && r.type !== category.value) ||
        (filter.value === "当前" && !r.loaded) ||
        (filter.value === "历史" && r.loaded) ||
        (filter.value === "有估算" && r.remaining === null)
      )
        return false;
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
    const name = row.name.toUpperCase().startsWith(row.type.toUpperCase())
      ? row.name
      : row.type + " · " + row.name;
    if (!map.has(name)) map.set(name, []);
    map.get(name)!.push(row);
  }
  return Array.from(map.entries()).sort(([a], [b]) => a.localeCompare(b));
});
</script>
<template>
  <div class="row title">
    <h1>耗材库</h1>
    <span class="muted" v-if="ready">{{ rows.length }} 条记录</span>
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
    <div class="filters" role="group" aria-label="筛选耗材">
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
      <select aria-label="耗材类型" v-model="category">
        <option value="">全部材料</option>
        <option v-for="type in types" :key="type">{{ type }}</option></select
      ><label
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
        <span>耗材</span><span>最近位置</span><span>余量估算</span
        ><span>最近识别</span>
      </div>
      <details open v-for="[name, items] in groups" :key="name">
        <summary>
          <ChevronDown /><b>{{ name }}</b
          ><span>{{ items.length }} 条</span>
        </summary>
        <div v-for="r in items" :key="r.id" class="columns supply">
          <div class="material">
            <div
              class="sample"
              :style="r.color ? { '--spool': '#' + r.color } : {}"
            >
              <Spool v-if="!r.color" /><span v-else />
            </div>
            <div>
              <b>{{ r.name }}</b>
              <div class="note">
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
              }}{{ !r.identified ? " · 无标签" : "" }}
            </div>
          </div>
          <div class="estimate">
            <template v-if="r.remaining !== null && r.remainingAt">
              <div class="gauge">
                <b>约 {{ r.remaining }}%</b>
                <div class="track">
                  <div :style="{ width: r.remaining + '%' }" />
                </div>
              </div>
              <div class="note">
                {{ r.remainingAt < r.lastSeen ? "上次估算" : "更新" }}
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
                {{
                  r.model === "A1" || r.slot.startsWith("外置")
                    ? "不支持读取"
                    : "没有可靠估算"
                }}
              </div></template
            >
          </div>
          <div class="seen">
            <span>{{ time(r.lastSeen) }}</span>
            <div class="note">首次 {{ time(r.firstSeen) }}</div>
          </div>
        </div>
      </details></template
    >
    <div v-else-if="ready" class="empty">
      {{ rows.length ? "没有符合条件的耗材" : "尚未识别到耗材" }}
    </div>
  </section>
  <p class="note explanation">
    有标签的耗材按卷记录，无标签的按设备、槽位和规格归类。历史记录表示当前未识别到，余量以标注的更新时间为准。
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
  gap: 4px;
}
.filters button {
  padding: 8px 15px;
  border-radius: 8px;
  color: var(--sub);
  font-size: 14px;
  white-space: nowrap;
}
.filters button:hover {
  background: var(--card);
}
.filters button[aria-pressed="true"] {
  font-weight: 650;
  background: var(--pale);
  color: var(--green);
}
label {
  padding: 0 12px;
  gap: 8px;
  border-radius: 8px;
  border: 1px solid var(--line);
  color: var(--sub);
  background: var(--card);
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
  padding: 17px 22px;
  align-items: center;
  overflow-wrap: anywhere;
}
.headings {
  font-size: 13px;
  color: var(--sub);
  padding-block: 13px;
  background: color-mix(in srgb, var(--card), var(--bg) 50%);
}
.supply {
  border-top: 1px solid var(--line);
}
.supply:hover {
  background: color-mix(in srgb, var(--card), var(--bg) 50%);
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
  background: var(--spool);
  border: 1px solid #83999455;
  display: grid;
  place-items: center;
  box-shadow: inset 0 0 0 3px #ffffff42;
}
.sample span:after {
  content: "";
  width: 11px;
  height: 11px;
  border-radius: 50%;
  background: var(--card);
  border: 1px solid #73898366;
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
  font-size: 14px;
  min-width: 60px;
}
.track {
  flex: 1;
  max-width: 110px;
  margin: 0;
  height: 5px;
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
    flex: 1;
    padding: 8px;
  }
}
summary {
  list-style: none;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 11px 20px;
  cursor: pointer;
  background: color-mix(in srgb, var(--pale) 43%, var(--card));
  color: var(--green);
  border-top: 1px solid var(--line);
}
summary::-webkit-details-marker {
  display: none;
}
summary span {
  font-size: 12px;
  color: var(--sub);
}
summary svg {
  width: 16px;
  height: 16px;
}
details:not([open]) summary svg {
  transform: rotate(-90deg);
}
@media (prefers-reduced-motion: no-preference) {
  summary svg {
    transition: transform 0.16s;
  }
}
.pickers {
  display: flex;
  gap: 10px;
  min-width: 0;
}
select {
  padding: 8px 12px;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 8px;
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
  select {
    max-width: 35%;
    padding: 6px;
  }
  summary {
    padding-inline: 13px;
  }
}
</style>
