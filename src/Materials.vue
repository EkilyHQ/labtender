<script setup lang="ts">
import MaterialSample from "./MaterialSample.vue";
import { updatedAt } from "./studioHealth";
import { NativeSelect } from "@/components/ui/native-select";
import { Empty, EmptyTitle } from "@/components/ui/empty";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card } from "@/components/ui/card";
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
  ChevronDown,
  Scale,
  RefreshCw,
  LoaderCircle,
} from "@lucide/vue";
import { sharedCatalog, type Catalog, type SharedNode } from "./mesh";
import type { LinkCard } from "./chat";
const emit = defineEmits<{ pick: [card: LinkCard]; dismiss: [] }>();
const props = defineProps<{
  picking?: boolean;
  localNode?: string;
  reference?: LinkCard;
  manage?: boolean;
  offline: boolean;
  nodes: SharedNode[];
  connections?: string;
}>();
type Supply = FilamentColor & {
  id: string;
  rawId: string;
  studioId?: string;
  studioNode?: string;
  deviceId?: string;
  owner?: string;
  snapshot?: number;
  kind?: "ribbon";
  physical?: string;
  removed?: boolean;
  host?: string;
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
const rollSources = ref<Supply[]>([]),
  observations = ref<Supply[]>([]);
// Preserve each catalog address for price edits even if another host
// becomes the newest reader while the dialog is open.
function supplyKey(r: Supply) {
  if (r.kind !== "ribbon")
    return r.identified === true && /^[a-f0-9]{24}$/.test(r.rawId)
      ? "roll:" + r.rawId
      : "source:" + r.id;

  return r.physical && /^[a-f0-9]{64}$/.test(r.physical) && r.slot
    ? JSON.stringify([r.physical, r.slot])
    : r.id;
}
function stamp(r: Supply) {
  return r.remaining !== null &&
    Number.isInteger(r.remaining) &&
    r.remaining >= 0 &&
    r.remaining <= 100 &&
    Number.isFinite(r.remainingAt) &&
    (r.remainingAt ?? 0) > 0
    ? r.remainingAt!
    : 0;
}
// The live slot and the most recent measurement can have different readers.
// A replica's wall clock is not evidence that it has replaced either.
function inSlot(r: Supply) {
  return !r.snapshot && !r.studioId && r.loaded;
}
function readingRank(r: Supply) {
  if (!stamp(r)) return 0;
  if (r.snapshot || r.studioId || r.removed) return 1;
  return r.kind === "ribbon" ||
    (inSlot(r) && r.remainingSupported && stamp(r) === r.lastSeen)
    ? 2
    : 1;
}
function compareReading(a: Supply, b: Supply) {
  return readingRank(b) - readingRank(a) || stamp(b) - stamp(a);
}
function newer(a: Supply, b: Supply) {
  return Number(inSlot(b)) - Number(inSlot(a)) ||
    b.lastSeen - a.lastSeen ||
    Number(!!a.snapshot) - Number(!!b.snapshot) ||
    Number(!!a.studioId) - Number(!!b.studioId);
}
function grouped(list: Supply[]) {
  const groups = new Map<string, Supply[]>();
  for (const r of list) {
    const key = supplyKey(r);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(r);
  }
  for (const group of groups.values())
    group.sort(
      (a, b) =>
        compareReading(a, b) ||
        Number(!!a.snapshot) - Number(!!b.snapshot) ||
        Number(b.loaded) - Number(a.loaded) ||
        b.lastSeen - a.lastSeen ||
        a.id.localeCompare(b.id),
    );
  return groups;
}
const bySlot = computed(() => grouped(observations.value));
const byRoll = computed(() => grouped(rollSources.value));
function records(r: Supply) {
  return (r.kind === "ribbon" ? bySlot : byRoll).value.get(supplyKey(r)) ?? [r];
}
// The last printer to see a roll may not have a remaining-level sensor.
function withReading(location: Supply): Supply {
  const group = records(location);
  const reader = group[0];
  if (group.length === 1 || location.kind === "ribbon") return location;
  return {
    ...location,
    firstSeen: Math.min(...group.map((r) => r.firstSeen)),
    remaining: stamp(reader) ? reader.remaining : null,
    remainingAt: stamp(reader) ? reader.remainingAt : null,
    remainingSource: stamp(reader)
      ? [reader.remainingSource || reader.device, reader.slot]
          .filter(Boolean)
          .join(" · ")
      : undefined,
  };
}
const rolls = computed(() =>
  Array.from(byRoll.value.values(), (group) => {
    const latest = group.reduce((a, b) => newer(a, b) > 0 ? b : a);
    return withReading(latest);
  }),
);
const ribbons = computed(() =>
  Array.from(bySlot.value.values())
    .filter((g) => g.some((r) => !r.removed))
    .map((g) => g[0]),
);
const archived = computed(() =>
  Array.from(bySlot.value.values())
    .filter((g) => g.every((r) => r.removed))
    .flat()
    .filter((r) =>
      [r.device, r.model, r.type, r.host]
        .join(" ")
        .toLowerCase()
        .includes(query.value.trim().toLowerCase()),
    ),
);
const sources = computed(() => [...rollSources.value, ...observations.value]);
const rows = computed(() => [...rolls.value, ...ribbons.value]);
function refreshPrice(id: string, amount: number | null) {
  const row = sources.value.find((item) => item.id === id);
  if (row)
    for (const source of records(row)) {
      if (source.rawId === row.rawId) source.pricePerGram = amount;
    }
}

const query = ref(""),
  filter = ref("全部"),
  error = ref(""),
  loading = ref(false),
  ready = ref(false);
const now = ref(Date.now() / 1000);
function age(timestamp: number) {
  const seconds = now.value - timestamp;
  if (seconds < -2) return updatedAt(timestamp);
  if (seconds < 60) return "刚刚";
  if (seconds < 3600) return Math.floor(seconds / 60) + " 分钟前";
  if (seconds < 86400) return Math.floor(seconds / 3600) + " 小时前";
  return Math.floor(seconds / 86400) + " 天前";
}
let timer: number;
const catalogs = new Map<string, Catalog>();
let ctrl: AbortController | undefined;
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
      (parts, localFailure) => {
        const next: Supply[] = [],
          nextRibbons: Supply[] = [];
        for (const { node, data, snapshot } of parts) {
          const project = (item: Supply) => ({
            ...item,
            rawId: item.id,
            owner: node?.nodeId ?? item.studioNode,
            host: node?.name ?? (item.studioNode ? "工作室" : "本机"),
            id: node || item.studioNode
              ? (node?.nodeId ?? item.studioNode) + ":" + item.id
              : item.id,
            loaded: !snapshot && item.loaded,
            snapshot,
          });
          next.push(...data.items.map(project));
          nextRibbons.push(...(data.ribbons ?? []).map(project));
        }
        const unique = (values: Supply[]) => {
          const known = new Map<string, Supply>();
          for (const row of values) {
            const old = known.get(row.id);
            if (!old) {
              known.set(row.id, row);
              continue;
            }
            const [location, other] = newer(old, row) > 0 ? [row, old] : [old, row];
            // A local catalog can name exactly the same reader as a direct
            // response. Keep the reader's address even without a level sensor.
            if (compareReading(location, other) > 0 && supplyKey(location) === supplyKey(other)) {
              known.set(row.id, { ...location, remaining: other.remaining,
                remainingAt: other.remainingAt, remainingSource: other.remainingSource || other.device });
            } else {
              known.set(row.id, location);
            }
          }
          return Array.from(known.values());
        };
        rollSources.value = unique(next);
        observations.value = unique(nextRibbons);
        ready.value = true;
        error.value =
          localFailure && !next.length && !nextRibbons.length
            ? "暂时无法读取耗材记录"
            : "";
      },
      force,
    );
  } catch {
    if (!request.signal.aborted && !rows.value.length)
      error.value = "暂时无法读取耗材记录";
  } finally {
    if (!request.signal.aborted) loading.value = false;
  }
}
watch(
  () =>
    [
      props.connections,
      props.nodes
        .map((n) => n.nodeId)
        .sort()
        .join(","),
    ].join("|"),
  () => load(),
);
function resume() {
  if (!document.hidden && !loading.value) void load();
}
onMounted(() => {
  load();
  timer = window.setInterval(resume, 10000);
  document.addEventListener("visibilitychange", resume);
  window.addEventListener("online", resume);
});
onBeforeUnmount(() => {
  clearInterval(timer);
  document.removeEventListener("visibilitychange", resume);
  window.removeEventListener("online", resume);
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
        records(r)
          .map((x) => [x.device, x.host, x.model, x.slot].join(" "))
          .join(" "),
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
const detail = computed(() => {
  const row = sources.value.find((r) => r.id === selectedId.value);
  return row && withReading(row);
});
function refKey(r: Supply) {
  if (r.kind === "ribbon" && r.physical && /^[a-f0-9]{64}$/.test(r.physical))
    return "ribbon:" + r.physical + ":" + r.slot;
  return (supplyKey(r).startsWith("roll:") ? "roll:" : "source:") + r.rawId;
}
const referenced = computed(() => {
  const c = props.reference;
  if (!c) return;
  const match = rows.value.find(
    (r) =>
      refKey(r) === c.key &&
      (!c.key.startsWith("source:") || (r.owner || props.localNode) === c.node),
  );
  return match;
});
watch(
  referenced,
  (r) => {
    if (!props.reference || !r || selectedId.value) return;
    selectedId.value = r.id;
    nextTick(() => {
      if (detail.value) modal.value?.showModal();
    });
  },
  { immediate: true },
);
function inspect(r: Supply, event: MouseEvent) {
  if (props.picking) {
    const node = r.owner || props.localNode;
    if (!node) return;
    const label = [
      r.slot?.replaceAll(" · ", " / ") || "未装机",
      r.name || r.type,
      r.kind === "ribbon" ? "" : colorName(r),
      r.color ? "#" + r.color.slice(0, 6) : "",
      r.device,
    ]
      .filter(Boolean)
      .join(" · ");
    emit("pick", {
      type: "material",
      node,
      device: r.deviceId || "inventory",
      key: refKey(r),
      label: label.slice(0, 250),
    });
    return;
  }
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
  <template v-if="!reference">
    <div class="row title">
      <h1>耗材库</h1>
      <span class="muted" v-if="ready"
        >线材 {{ rolls.length }} 条 · 色带 {{ ribbons.length }} 台</span
      >
      <Button
        variant="soft"
        v-if="manage && !picking"
        class="row weights"
        aria-haspopup="dialog"
        @click="weights = true"
      >
        <Scale />卷重与余量
      </Button>
      <Button
        variant="ghost"
        size="icon"
        class="icon"
        :class="{ push: !manage }"
        aria-label="刷新耗材"
        :disabled="loading"
        @click="load(true)"
      >
        <RefreshCw :class="{ spin: loading }" />
      </Button>
    </div>
    <RollWeights
      v-if="manage && weights"
      :rolls="rolls.filter((r) => !r.snapshot)"
      @close="weights = false"
    />
    <div class="toolbar">
      <div
        class="filters segments bg-border/60"
        role="group"
        aria-label="按打印机类型筛选耗材"
      >
        <Button
          variant="segment"
          size="default"
          v-for="name in filters"
          :key="name"
          :aria-pressed="filter === name"
          @click="filter = name"
        >
          {{ name }}
        </Button>
      </div>
      <div class="pickers flex gap-2.5 min-w-0">
        <div class="material-select">
          <NativeSelect aria-label="耗材类型" v-model="category">
            <option value="">全部材料</option>
            <option v-for="type in types" :key="type">
              {{ type }}
            </option></NativeSelect
          ><ChevronDown aria-hidden="true" />
        </div>
        <label
          ><Search /><Input
            embedded
            type="search"
            placeholder="搜索材料、色号或设备"
            aria-label="搜索耗材"
            v-model="query"
        /></label>
      </div>
    </div>

    <p v-if="error && !loading" role="alert" class="error">
      {{ error }}
      <Button variant="link" size="inline" @click="load(true)">重试</Button>
    </p>
    <Card as="section" size="panel" class="library">
      <Empty
        v-if="!ready && !error"
        role="status"
        class="py-11 text-muted-foreground"
        >正在读取耗材…</Empty
      >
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
          <div class="tiles grid gap-3">
            <button
              v-for="r in items"
              :key="r.id"
              class="supply resource-tile"
              :class="{ choice: picking, ribbon: r.kind === 'ribbon' }"
              :aria-haspopup="picking ? undefined : 'dialog'"
              @click="inspect(r, $event)"
            >
              <MaterialSample :color="r.color" :ribbon="r.kind === 'ribbon'" />
              <span class="identity grid gap-0.5 min-w-0">
                <span class="tile-heading flex items-center min-w-0"
                  ><b :title="r.kind === 'ribbon' ? r.device : undefined">{{
                    r.kind === "ribbon" ? r.device : colorName(r)
                  }}</b>
                  <em v-if="r.loaded && r.slot.startsWith('外置')">{{
                    locationState(r)
                  }}</em>
                  <span
                    v-if="r.remainingAt || r.lastSeen"
                    class="age ml-auto pl-1 text-muted-foreground whitespace-nowrap"
                    :title="r.remainingAt ? '余量更新' : '最近识别'"
                    >{{ age(r.remainingAt || r.lastSeen) }}</span
                  >
                </span>
                <span
                  class="position flex items-center min-w-0 text-2xs text-muted-foreground whitespace-nowrap"
                >
                  <template v-if="r.remaining !== null && r.remainingAt">
                    <span
                      class="level flex-1 bg-border overflow-hidden"
                      aria-hidden="true"
                    >
                      <span :style="{ width: r.remaining + '%' }"></span>
                    </span>
                    <span
                      class="quantity ml-1 text-right tabular-nums text-accent-foreground font-semibold"
                      >{{ r.remaining }}%</span
                    >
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
      <Empty
        v-else-if="ready && loading && !rows.length"
        class="empty surface p-8"
        role="status"
      >
        <LoaderCircle class="spin" />正在读取耗材…
      </Empty>
      <Empty
        v-else-if="ready && !error"
        class="empty surface p-8"
        role="status"
      >
        <EmptyTitle>{{
          rows.length ? "没有符合条件的耗材" : "尚未识别到耗材"
        }}</EmptyTitle>
      </Empty>
    </Card>
    <details
      v-if="
        archived.length &&
        filter !== '3D 打印机' &&
        (!category || category === '色带')
      "
      class="mt-4 text-sm text-muted-foreground"
    >
      <summary class="cursor-pointer">
        已移除设备的色带记录 · {{ archived.length }} 条
      </summary>
      <Button
        v-for="r in archived"
        :key="r.id"
        variant="ghost"
        class="mt-2 h-auto whitespace-normal"
        @click="inspect(r, $event)"
        >{{ r.device }} · {{ amount(r) }} · {{ time(r.lastSeen) }}</Button
      >
    </details>
  </template>
  <div v-else-if="!referenced" class="p-4" role="status">
    {{ loading ? "正在读取耗材…" : "这条耗材记录在当前工作室不可用"
    }}<Button variant="ghost" @click="emit('dismiss')">返回</Button>
  </div>
  <dialog
    ref="modal"
    aria-labelledby="supply-title"
    @close="
      selectedId = undefined;
      if (reference) emit('dismiss');
    "
    @click.self="modal?.close()"
  >
    <div v-if="detail" class="details wrap-anywhere">
      <div class="row">
        <MaterialSample
          :color="detail.color"
          :ribbon="detail.kind === 'ribbon'"
        />

        <h2 id="supply-title">
          {{ detail.kind === "ribbon" ? "色带" : detail.name }}
        </h2>
        <Button
          variant="ghost"
          size="icon"
          class="icon push"
          aria-label="关闭耗材详情"
          autofocus
          @click="modal?.close()"
        >
          <X />
        </Button>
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
      <details
        v-if="detail.kind === 'ribbon' || records(detail).length > 1"
        class="grid gap-2 text-sm"
      >
        <summary class="cursor-pointer text-muted-foreground">
          识别记录 · {{ records(detail).length }} 条
        </summary>
        <div
          v-for="item in records(detail)"
          :key="item.id"
          class="flex flex-wrap items-center gap-2"
        >
          <span
            >{{
              item.kind === "ribbon"
                ? item.host
                : item.device + " · " + item.slot
            }}
            · {{ amount(item) }} · {{ age(item.remainingAt || item.lastSeen)
            }}{{
              item.removed
                ? " · 已移除"
                : item.id === detail.id
                  ? " · 当前记录"
                  : ""
            }}</span
          >
          <span v-if="item.pricePerGram != null"
            >{{ item.pricePerGram }} 元 / 克</span
          >
          <Button
            v-if="item.id !== detail.id"
            variant="soft"
            @click="inspect(item, $event)"
            >查看该记录</Button
          >
        </div>
      </details>
      <RollPrice
        v-if="manage && (editStarted || (!detail.snapshot && !offline))"
        :locked="!!detail.snapshot || offline"
        :id="detail.rawId"
        :key="detail.id"
        @saved="refreshPrice(detail.id, $event)"
      />
      <p v-if="detail.kind === 'ribbon'">单价按所选记录的色带槽位登记。</p>
      <p v-else-if="!detail.identified">
        单价按当前设备、槽位和耗材资料登记。可在「卷重与余量」登记无标签卷。
      </p>
      <p v-if="detail.kind === 'ribbon'">色带按设备记录，不推算相纸张数。</p>
      <p v-if="detail.snapshot || offline">
        {{ updatedAt(detail.snapshot || detail.lastSeen) }} · 暂不可编辑
      </p>
      <p v-else-if="!detail.loaded">当前未识别到这条耗材，以上为历史记录。</p>
    </div>
  </dialog>
</template>
<style scoped src="./resourceTile.css"></style>
<style scoped>
.weights {
  margin-left: auto;
  padding: 8px 12px;
  border-radius: 10px;
  background: var(--accent);
  color: var(--accent-foreground);
  font-weight: 550;
  white-space: nowrap;
}
.toolbar,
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
label {
  padding: 0 12px;
  gap: 8px;
  border-radius: 10px;
  border: 1px solid var(--input);
  color: var(--muted-foreground);
  background: var(--card);
}
label:focus-within {
  border-color: var(--accent-foreground);
  box-shadow: 0 0 0 3px
    color-mix(in srgb, var(--accent-foreground) 16%, transparent);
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
  color: var(--foreground);
}
.library {
  padding: 0;
  background: none;
  box-shadow: none;
  border: 0;
  container: inventory / inline-size;
}
.tiles {
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 204px), 1fr));
  padding: 4px 3px 16px;
}
.identity {
  grid-column: 2/-1;
}
.tile-heading {
  flex-wrap: wrap;
}
.age {
  font-size: 11px;
}
.identity b {
  font-size: 15px;
  white-space: nowrap;
  text-overflow: ellipsis;
  overflow: hidden;
}
.ribbon .tile-heading {
  flex-wrap: nowrap;
}
.tile-heading em {
  font-size: 11px;
  font-style: normal;
  margin-left: 6px;
  color: var(--muted-foreground);
  background: var(--background);
  padding: 2px 4px;
  border-radius: 5px;
}
.level {
  height: 5px;
  border-radius: 99px;
}
.level > span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--accent-foreground);
}
.quantity {
  width: 3.25em;
}
dialog {
  background: var(--card);
  color: var(--foreground);
  padding: 0;
  border: 1px solid var(--border);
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
  color: var(--muted-foreground);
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
  color: var(--muted-foreground);
}
select {
  appearance: none;
  -webkit-appearance: none;
  width: 100%;
  text-overflow: ellipsis;
  font: inherit;
  padding: 8px 33px 8px 12px;
  background: var(--card);
  border: 1px solid var(--input);
  border-radius: 10px;
  color: var(--foreground);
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
