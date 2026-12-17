<script setup lang="ts">
import RollWeights from "./RollWeights.vue";
import RollPrice from "./RollPrice.vue";
import FoldGroup from "./FoldGroup.vue";
import { colorName, type FilamentColor } from "./filamentColors";
import {
  computed,
  nextTick,
  ref,
  watch,
  onMounted,
  onBeforeUnmount,
} from "vue";
import {
  X,
  Search,
  Spool,
  Palette,
  ChevronDown,
  Scale,
  RefreshCw,
} from "lucide-vue-next";
import { sharedCatalog, type Catalog, type SharedNode } from "./mesh";
const props = defineProps<{
  manage?: boolean;
  offline: boolean;
  nodes: SharedNode[];
  connections?: string;
}>();
type Supply = FilamentColor & {
  id: string;
  snapshot?: number;
  kind?: "ribbon";
  name: string;
  type: string;
  profile?: string | null;
  identified?: boolean;
  device: string;
  model: string;
  slot: string;
  loaded: boolean;
  lastSeen: number;
  firstSeen: number;
  pricePerGram?: number | null;
  remaining: number | null;
  remainingSupported: boolean;
  remainingAt: number | null;
  remainingSource?: string;
};
const weights = ref(false);
const collapsed = ref(new Set<string>());
function toggle(name: string) {
  if (collapsed.value.has(name)) collapsed.value.delete(name);
  else collapsed.value.add(name);
}
const rolls = ref<Supply[]>([]),
  ribbons = ref<Supply[]>([]);
const rows = computed(() => [...rolls.value, ...ribbons.value]);
function refreshPrice(id: string, amount: number | null) {
  const row = rows.value.find((item) => item.id === id);
  if (row) row.pricePerGram = amount;
}

const query = ref(""),
  filter = ref("全部"),
  error = ref(""),
  loading = ref(false),
  ready = ref(false);
const now = ref(Date.now() / 1000);
function age(timestamp: number) {
  const seconds = now.value - timestamp;
  if (seconds < 60) return "刚刚";
  if (seconds < 3600) return Math.floor(seconds / 60) + " 分钟前";
  if (seconds < 86400) return Math.floor(seconds / 3600) + " 小时前";
  return Math.floor(seconds / 86400) + " 天前";
}
let timer: number;
const catalogs = new Map<string, Catalog>();
let ctrl: AbortController | undefined;
const syncNote = ref("");
async function load(force = false) {
  now.value = Date.now() / 1000;
  ctrl?.abort();
  const request = (ctrl = new AbortController());
  loading.value = true;
  try {
    await sharedCatalog(
      props.nodes,
      "materials",
      request.signal,
      catalogs,
      (parts, note, localFailure) => {
        const next: Supply[] = [],
          nextRibbons: Supply[] = [];
        for (const { node, data, snapshot } of parts) {
          const project = (item: Supply) => ({
            ...item,
            id: node ? node.nodeId + ":" + item.id : item.id,
            device: node ? item.device + " · " + node.name : item.device,
            loaded: !snapshot && item.loaded,
            snapshot,
          });
          next.push(...data.items.map(project));
          nextRibbons.push(...(data.ribbons ?? []).map(project));
        }
        rolls.value = next;
        ribbons.value = nextRibbons;
        ready.value = true;
        error.value = localFailure
          ? "暂时无法更新耗材记录"
          : parts.find((part) => part.data.error)?.data.error || "";
        syncNote.value = note;
      },
      force,
    );
  } catch {
    if (!request.signal.aborted) error.value = "暂时无法更新耗材记录";
  } finally {
    if (!request.signal.aborted) loading.value = false;
  }
}
watch(
  () =>
    [props.connections, props.nodes.map((n) => n.nodeId).join(",")].join("|"),
  () => load(),
);
onMounted(() => {
  load();
  timer = window.setInterval(() => {
    if (!document.hidden && !loading.value) load();
  }, 10000);
});
onBeforeUnmount(() => {
  clearInterval(timer);
  ctrl?.abort();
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
        r.colorNumber,
        r.color && "#" + r.color,
        r.model,
        r.device,
        r.kind === "ribbon" ? "" : colorName(r),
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
const modal = ref<HTMLDialogElement>();
const selectedId = ref<string>();
// A temporary refresh failure locks an already open editor without
// unmounting the form. Never open an editor from a snapshot alone.
const editStarted = ref(false);
const detail = computed(() =>
  rows.value.find((r) => r.id === selectedId.value),
);
function inspect(r: Supply, event: MouseEvent) {
  (event.currentTarget as HTMLElement).focus({ preventScroll: true });
  selectedId.value = r.id;
  editStarted.value = !r.snapshot && !props.offline;
  nextTick(() => {
    if (detail.value) modal.value?.showModal();
  });
}
watch(detail, (r) => {
  if (!r) modal.value?.close();
  else if (!r.snapshot && !props.offline) editStarted.value = true;
});
function locationState(r: Supply) {
  return !r.loaded ? "历史" : r.slot.startsWith("外置") ? "已配置" : "当前";
}
function amount(r: Supply) {
  return r.remaining !== null && r.remainingAt
    ? (r.kind === "ribbon" ? "" : "约 ") + r.remaining + "%"
    : "余量未知";
}
</script>
<template>
  <div class="row title">
    <h1>耗材库</h1>
    <span class="muted" v-if="ready"
      >线材 {{ rolls.length }} 条 · 色带 {{ ribbons.length }} 台</span
    >
    <button
      v-if="manage"
      class="row weights"
      aria-haspopup="dialog"
      @click="weights = true"
    >
      <Scale />卷重与余量
    </button>
    <button
      class="icon"
      :class="{ push: !manage }"
      aria-label="刷新耗材"
      :disabled="loading"
      @click="load(true)"
    >
      <RefreshCw :class="{ spin: loading }" />
    </button>
  </div>
  <RollWeights
    v-if="manage && weights"
    :rolls="rolls.filter((r) => !r.snapshot)"
    @close="weights = false"
  />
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
  <p v-if="syncNote" class="muted" role="status">{{ syncNote }}</p>
  <p v-if="error || offline" role="alert" class="error">
    {{ error || "看板连接中断，以下为上次读取结果" }}
  </p>
  <section class="library">
    <div v-if="!ready && !error" role="status" class="empty">正在读取耗材…</div>
    <template v-else-if="visible.length">
      <FoldGroup
        v-for="([name, items], index) in groups"
        :key="name"
        :panel="'supplies-' + index"
        :name="name"
        :count="items.length"
        :unit="items[0].kind === 'ribbon' ? '台' : '条'"
        :collapsed="collapsed.has(name)"
        @toggle="toggle(name)"
      >
        <div class="tiles">
          <button
            v-for="r in items"
            :key="r.id"
            class="supply"
            :class="{ ribbon: r.kind === 'ribbon' }"
            aria-haspopup="dialog"
            @click="inspect(r, $event)"
          >
            <span
              class="sample"
              :style="r.color ? { '--spool': '#' + r.color } : {}"
              aria-hidden="true"
              ><Palette v-if="r.kind === 'ribbon'" /><Spool
                v-else-if="!r.color" /><span v-else
            /></span>
            <span class="identity">
              <span class="tile-heading"
                ><b :title="r.kind === 'ribbon' ? r.device : undefined">{{
                  r.kind === "ribbon" ? r.device : colorName(r)
                }}</b>
                <em v-if="r.snapshot">快照</em>
                <em v-else-if="r.loaded && r.slot.startsWith('外置')">{{
                  locationState(r)
                }}</em>
                <span
                  v-if="r.remainingAt || r.lastSeen"
                  class="age"
                  :title="r.remainingAt ? '余量更新' : '最近识别'"
                  >{{ age(r.remainingAt || r.lastSeen) }}</span
                >
              </span>
              <span class="position">
                <template v-if="r.remaining !== null && r.remainingAt">
                  <span class="level" aria-hidden="true">
                    <span :style="{ width: r.remaining + '%' }"></span>
                  </span>
                  <span class="quantity">{{ r.remaining }}%</span>
                </template>
                <template v-else>余量未知</template>
              </span>
              <small v-if="r.pricePerGram != null">
                {{ Number(r.pricePerGram.toPrecision(15)) }} 元 / 克
              </small>
            </span>
          </button>
        </div>
      </FoldGroup></template
    >
    <div v-else-if="ready" class="empty">
      {{ rows.length ? "没有符合条件的耗材" : "尚未识别到耗材" }}
    </div>
  </section>
  <dialog
    ref="modal"
    aria-labelledby="supply-title"
    @close="selectedId = undefined"
    @click.self="modal?.close()"
  >
    <div v-if="detail" class="details">
      <div class="row">
        <div
          class="sample"
          :style="detail.color ? { '--spool': '#' + detail.color } : {}"
          aria-hidden="true"
        >
          <Palette v-if="detail.kind === 'ribbon'" /><Spool
            v-else-if="!detail.color"
          /><span v-else />
        </div>
        <h2 id="supply-title">
          {{ detail.kind === "ribbon" ? "色带" : detail.name }}
        </h2>
        <button
          class="icon push"
          aria-label="关闭耗材详情"
          autofocus
          @click="modal?.close()"
        >
          <X />
        </button>
      </div>
      <dl>
        <div>
          <dt>最近位置</dt>
          <dd>{{ detail.device }} · {{ locationState(detail) }}</dd>
        </div>
        <div v-if="detail.kind === 'ribbon'">
          <dt>机型</dt>
          <dd>{{ detail.model }}</dd>
        </div>
        <template v-else>
          <div>
            <dt>槽位</dt>
            <dd>{{ detail.slot }}</dd>
          </div>
          <div>
            <dt>颜色</dt>
            <dd>
              {{
                detail.colorName && detail.color
                  ? detail.colorName + " · #" + detail.color
                  : colorName(detail)
              }}
            </dd>
          </div>
          <div v-if="detail.colorNumber">
            <dt>官方色号</dt>
            <dd>
              {{ detail.colorNumber
              }}{{ detail.colorSource === "rgb" ? " · 色值匹配" : "" }}
            </dd>
          </div>
          <div v-if="detail.identified">
            <dt>耗材 ID</dt>
            <dd>{{ detail.id.split(":").pop() }}</dd>
          </div>
          <div v-if="detail.profile">
            <dt>材料编号</dt>
            <dd>{{ detail.profile }}</dd>
          </div>
          <div>
            <dt>识别方式</dt>
            <dd>
              {{
                detail.identified
                  ? "标签识别"
                  : "无标签 · 按设备、槽位和规格归类"
              }}
            </dd>
          </div>
        </template>
        <div>
          <dt>余量</dt>
          <dd>{{ amount(detail) }}</dd>
        </div>
        <template v-if="detail.remaining !== null && detail.remainingAt">
          <div>
            <dt>
              {{
                detail.kind === "ribbon"
                  ? detail.loaded
                    ? "设备上报"
                    : "上次上报"
                  : detail.remainingAt < detail.lastSeen
                    ? "上次估算"
                    : "更新"
              }}
            </dt>
            <dd>{{ time(detail.remainingAt) }}</dd>
          </div>
          <div v-if="detail.remainingSource">
            <dt>余量来源</dt>
            <dd>来自 {{ detail.remainingSource }}</dd>
          </div>
        </template>
        <div v-else>
          <dt>读取情况</dt>
          <dd>
            {{ detail.remainingSupported ? "没有可靠估算" : "不支持读取" }}
          </dd>
        </div>
        <div>
          <dt>最近识别</dt>
          <dd>{{ time(detail.lastSeen) }}</dd>
        </div>
        <div>
          <dt>首次识别</dt>
          <dd>{{ time(detail.firstSeen) }}</dd>
        </div>
      </dl>
      <RollPrice
        v-if="manage && (editStarted || (!detail.snapshot && !offline))"
        :locked="!!detail.snapshot || offline"
        :id="detail.id.split(':').pop()!"
        :key="detail.id"
        @saved="refreshPrice(detail.id, $event)"
      />
      <p v-if="detail.kind === 'ribbon'">单价按打印机的色带槽位登记。</p>
      <p v-else-if="!detail.identified">
        单价按当前设备、槽位和耗材资料登记。可在「卷重与余量」登记无标签卷。
      </p>
      <p v-if="detail.kind === 'ribbon'">色带按设备记录，不推算相纸张数。</p>
      <p v-if="detail.snapshot">只读快照 · {{ time(detail.snapshot) }}</p>
      <p v-else-if="!detail.loaded">当前未识别到这条耗材，以上为历史记录。</p>
      <p v-if="offline || error" role="alert">
        暂时无法更新，显示上次读取结果。
      </p>
    </div>
  </dialog>
</template>
<style scoped>
.weights {
  margin-left: auto;
  padding: 8px 12px;
  border-radius: 10px;
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 550;
  white-space: nowrap;
}
.toolbar,
.filters,
label,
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
  background: none;
  box-shadow: none;
  border: 0;
  container: inventory / inline-size;
}
.tiles {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 204px), 1fr));
  gap: 12px;
  padding: 4px 3px 16px;
}
.supply {
  min-width: 0;
  display: grid;
  grid-template-columns: 40px minmax(0, 1fr);
  gap: 10px;
  align-items: center;
  background: var(--card);
  color: var(--ink);
  text-align: left;
  border: 1px solid var(--line);
  border-radius: 19px;
  padding: 14px 12px;
  box-shadow: var(--elevation);
}
.supply:hover {
  border-color: var(--field-focus);
  box-shadow: var(--hover-elevation);
}
.supply:focus-visible {
  outline-offset: 0;
}
.identity {
  grid-column: 2/-1;
  display: grid;
  gap: 2px;
  min-width: 0;
}
.tile-heading,
.position {
  display: flex;
  align-items: center;
  min-width: 0;
}
.tile-heading {
  flex-wrap: wrap;
}
.age {
  margin-left: auto;
  padding-left: 4px;
  color: var(--sub);
  font-size: 11px;
  white-space: nowrap;
}
.identity b {
  font-size: 15px;
  white-space: nowrap;
  text-overflow: ellipsis;
  overflow: hidden;
}
.position {
  font-size: 12px;
  color: var(--sub);
  white-space: nowrap;
}
.ribbon .tile-heading {
  flex-wrap: nowrap;
}
.ribbon .sample {
  background: conic-gradient(
    #fa626c,
    #ffb734,
    #f4e15c,
    #37c58b,
    #28bdec,
    #6861ee,
    #e76ab2,
    #fa626c
  );
  color: white;
}
.ribbon .sample svg {
  width: 62%;
  height: 62%;
  filter: drop-shadow(0 1px 2px #16244b66);
}
.tile-heading em {
  font-size: 11px;
  font-style: normal;
  margin-left: 6px;
  color: var(--sub);
  background: var(--bg);
  padding: 2px 4px;
  border-radius: 5px;
}
.level {
  flex: 1;
  height: 5px;
  border-radius: 99px;
  background: var(--line);
  overflow: hidden;
}
.level > span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--accent);
}
.quantity {
  width: 3.25em;
  margin-left: 4px;
  text-align: right;
  font-variant-numeric: tabular-nums;
  color: var(--accent);
  font-weight: 600;
}
.empty {
  text-align: center;
  padding: 45px 0;
  color: var(--sub);
}
dialog {
  background: var(--card);
  color: var(--ink);
  padding: 0;
  border: 1px solid var(--line);
  border-radius: 22px;
  width: min(420px, calc(100vw - 28px));
  max-height: 90dvh;
  box-shadow: 0 20px 70px #09173535;
  overscroll-behavior: contain;
}
dialog::backdrop {
  background: #09173266;
  backdrop-filter: blur(4px);
}
.details {
  padding: clamp(16px, 4vw, 24px);
  overflow-wrap: anywhere;
}
.details h2 {
  font-size: 19px;
  flex: 1;
  min-width: 0;
}
dl {
  margin: 16px 0 0;
}
dl div {
  display: flex;
  justify-content: space-between;
  gap: 14px;
  padding: 10px 0;
  border-top: 1px solid var(--hairline);
  font-size: 14px;
}
dt,
.details p {
  color: var(--sub);
  flex: none;
}
dd {
  margin: 0;
  text-align: right;
  font-weight: 500;
}
.details p {
  font-size: 13px;
  margin: 10px 0 0;
}
@media (prefers-reduced-motion: no-preference) {
  dialog[open] {
    animation: enter 0.18s ease-out;
  }
  @keyframes enter {
    from {
      opacity: 0;
      transform: translateY(7px) scale(0.98);
    }
  }
  .supply {
    transition:
      background 0.16s,
      border-color 0.16s,
      transform 0.16s;
  }
  .supply:active {
    transform: scale(0.98);
  }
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
@container inventory (min-width: 346px) and (max-width: 453px) {
  .tiles {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 9px;
  }
  .supply {
    padding: 11px;
    grid-template-columns: 32px minmax(0, 1fr);
    gap: 8px;
  }
  .supply .sample {
    width: 32px;
    height: 32px;
  }
  .identity b {
    font-size: 13px;
  }
  .position {
    font-size: 11px;
    gap: 3px;
  }
}
@media (max-width: 600px) {
  .title:has(.weights) .muted {
    width: 100%;
    order: 1;
  }
  .weights {
    font-size: 13px;
    gap: 5px;
    padding: 7px 9px;
  }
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
}
</style>
