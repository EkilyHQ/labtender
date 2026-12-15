<script setup lang="ts">
import {
  computed,
  ref,
  shallowRef,
  watch,
  onMounted,
  onBeforeUnmount,
} from "vue";
import {
  ChevronDown,
  Check,
  Folder,
  FileBox,
  FolderOpen,
  RefreshCw,
  Search,
  LoaderCircle,
  Clock3,
  ListOrdered,
} from "lucide-vue-next";
import {
  bytes,
  filename,
  filters,
  isStored,
  matches,
  plateNumbers,
  findPlate,
  nozzleSummary,
  materialTitle,
  preview,
  stagedPreview,
  type PrintFile,
  type FileUse,
} from "./fileLibrary";
import type { TaskTarget } from "./taskDetails";
import FileFolders from "./FileFolders.vue";
import { ALL_FILES, folderPath, type Organization } from "./fileFolders";
import FileDialog from "./FileDialog.vue";
import type { Device, PrintQueue } from "./devices";
import ReprintDialog from "./ReprintDialog.vue";
import CacheSettings, { type CacheStats } from "./CacheSettings.vue";
const props = defineProps<{
  offline: boolean;
  manage: boolean;
  devices: Device[];
  connections: string;
}>();
const emit = defineEmits<{
  task: [target: TaskTarget];
  queue: [id: string, queue: PrintQueue];
}>();
const cache = shallowRef<CacheStats>();
const draft = ref<{ device: string; sha256: string; plate: number }>();
const target = computed(() =>
  props.devices.find((d) => d.id === draft.value?.device),
);
function queued(queue: PrintQueue) {
  if (draft.value) emit("queue", draft.value.device, queue);
  draft.value = undefined;
  selected.value = undefined;
  refresh();
}
watch(
  () => props.connections,
  () => refresh(),
);
const items = shallowRef<PrintFile[]>();
const busy = ref(false),
  error = ref(""),
  query = ref(""),
  filter = ref(""),
  device = ref("");
const selected = ref<string>();
const pageSize = 24;
const organization = shallowRef<Organization>();
const location = ref(ALL_FILES);
const selection = ref<string[] | null>(null);
const folderNames = computed(() => {
  const folders = organization.value?.folders ?? [];
  const byId = new Map(folders.map((f) => [f.id, f]));
  return new Map(
    folders.map((f) => [
      f.id,
      folderPath(byId, f.id)
        .map((p) => p.name)
        .join(" / "),
    ]),
  );
});
function updateFolders(data?: Organization) {
  // A refresh can race the response to a local edit.
  if (data && organization.value && data.revision < organization.value.revision)
    return;
  organization.value = data;
  if (!data || (location.value > 0 && !folderNames.value.has(location.value)))
    location.value = ALL_FILES;
  if (!data) selection.value = null;
}
watch(
  () => props.manage,
  (allowed) => {
    if (!allowed) updateFolders();
    else refresh();
  },
);
const limit = ref(pageSize);
const unavailable = ref(new Set<string>());
const controller = new AbortController();
let timer: number;
async function load() {
  if (busy.value) return;
  busy.value = true;
  try {
    const response = await fetch("/api/v1/files", {
      signal: controller.signal,
      cache: "no-store",
    });
    if (!response.ok) throw Error();
    const data = await response.json();
    if (!Array.isArray(data.items)) throw Error();
    if (props.manage) updateFolders(data.organization);
    cache.value = props.manage ? data.cache : undefined;
    error.value = data.partial
      ? "部分主机的文件未同步"
      : data.error
        ? "部分任务尚未同步"
        : "";
    items.value = data.items;
    if (selected.value && !detail.value) selected.value = undefined;
  } catch {
    if (!controller.signal.aborted)
      error.value = items.value ? "文件列表未更新" : "暂时无法读取文件列表";
  } finally {
    busy.value = false;
  }
}
function refresh() {
  if (!document.hidden) load();
}
onMounted(() => {
  load();
  timer = window.setInterval(refresh, 30000);
  document.addEventListener("visibilitychange", refresh);
});
onBeforeUnmount(() => {
  clearInterval(timer);
  document.removeEventListener("visibilitychange", refresh);
  controller.abort();
});
const devices = computed(() => {
  const names = new Map<string, string>();
  for (const f of items.value ?? [])
    for (const use of f.uses)
      if (!names.has(use.device)) names.set(use.device, use.printer);
  return names;
});
watch(devices, (values) => {
  if (!values.has(device.value)) device.value = "";
});
watch([filter, query, device, location], () => (limit.value = pageSize));
watch(
  () => props.offline,
  (offline) => {
    if (!offline) refresh();
  },
);
const detail = computed(() =>
  items.value?.find((f) => f.sha256 === selected.value),
);
const filtered = computed(() => {
  const results = [];
  for (const file of items.value ?? []) {
    const folder = organization.value?.placements[file.sha256] ?? 0;
    if (location.value !== ALL_FILES && folder !== location.value) continue;
    const path = folderNames.value.get(folder);
    const search = path
      ?.toLowerCase()
      .includes(query.value.trim().toLowerCase())
      ? ""
      : query.value;
    const use = matches(file, filter.value, device.value, search);
    if (!use) continue;
    const plate = findPlate(file, use, query.value) ?? plateNumbers(use)[0];
    // A staged upload can include plates without a stored preview.
    const stored =
      use.kind !== "staged"
        ? use
        : (file.uses.filter(isStored).find((u) => u.plate === plate) ??
          stagedPreview(file, plate));
    const base = stored ? preview(file, stored) : "";
    const queued = file.uses.some((u) => u.kind === "queue");
    const mcp = file.uses.some((u) => u.source === "mcp");
    const slice = file.slices?.[plate];
    const spec = nozzleSummary(slice?.nozzles);
    const colors = slice?.filaments ?? [];
    results.push({
      file,
      use,
      base,
      queued,
      mcp,
      slice,
      spec,
      colors,
      plate,
      path: path ?? (folderNames.value.size ? "未归类" : ""),
    });
  }
  return results;
});
const total = computed(() =>
  bytes(filtered.value.reduce((n, item) => n + item.file.size, 0)),
);
function inspect(file: PrintFile, event: MouseEvent) {
  (event.currentTarget as HTMLElement).focus({ preventScroll: true });
  if (selection.value) {
    const i = selection.value.indexOf(file.sha256);
    if (i !== -1) selection.value.splice(i, 1);
    else if (selection.value.length < 512) selection.value.push(file.sha256);
    return;
  }
  selected.value = file.sha256;
}
function reset() {
  query.value = device.value = filter.value = "";
}
function retry() {
  unavailable.value.clear();
  load();
}
function compactTime(seconds: number) {
  const m = Math.ceil(seconds / 60);
  return m >= 60
    ? Math.floor(m / 60) + "小时" + (m % 60 ? (m % 60) + "分" : "")
    : m + " 分钟";
}
function displayName(use: FileUse) {
  return filename(use).replace(/(?:\.gcode)?\.3mf$/i, "") || filename(use);
}
</script>
<template>
  <div class="row title">
    <h1>文件</h1>
    <span v-if="items" class="muted" aria-live="polite"
      >{{ filtered.length }} 个文件 · {{ total }}</span
    >
    <CacheSettings
      v-if="manage && cache"
      class="push"
      :stats="cache"
      @changed="retry"
    />
    <button
      class="icon"
      :class="{ push: !manage || !cache }"
      type="button"
      :disabled="busy"
      aria-label="刷新文件"
      @click="retry"
    >
      <RefreshCw :class="{ spin: busy }" />
    </button>
  </div>
  <div class="library">
    <div class="toolbar">
      <div class="filters" role="group" aria-label="筛选文件">
        <button
          v-for="[key, name] in filters"
          :key="key"
          :aria-pressed="filter === key"
          @click="filter = key"
        >
          {{ name }}
        </button>
      </div>
      <div class="pickers">
        <label class="picker"
          ><select v-model="device" aria-label="筛选设备">
            <option value="">全部设备</option>
            <option v-for="[id, name] in devices" :value="id" :key="id">
              {{ name }}
            </option></select
          ><ChevronDown aria-hidden="true"
        /></label>
        <label class="search"
          ><Search aria-hidden="true" /><input
            v-model="query"
            type="search"
            aria-label="搜索文件、设备或耗材"
            :placeholder="
              folderNames.size
                ? '搜索文件、文件夹或耗材'
                : '搜索文件、设备或耗材'
            "
        /></label>
      </div>
    </div>
    <div class="notice" v-if="error || offline" role="alert">
      {{ error || "看板连接中断，正在重新连接…"
      }}<button type="button" :disabled="busy" @click="retry">重试</button>
    </div>
    <FileFolders
      v-if="manage && items && organization"
      v-model:location="location"
      v-model:selection="selection"
      :data="organization"
      :files="items"
      :offline="offline"
      @changed="updateFolders"
      @refresh="retry"
    />
    <div v-if="!items && busy" role="status" class="empty">
      <LoaderCircle class="spin" />正在读取文件…
    </div>
    <div v-else-if="items && !filtered.length" role="status" class="empty">
      <FolderOpen aria-hidden="true" /><template
        v-if="filter || device || query"
        >没有符合条件的文件<button @click="reset">清除筛选</button></template
      ><template v-else-if="location === 0">所有文件均已归类</template>
      <template v-else-if="location > 0"
        >此文件夹中还没有文件
        <button @click="location = ALL_FILES">查看全部文件</button></template
      >
      <template v-else
        >暂无文件<span>已归档的 3MF 和排队中的切片会显示在这里</span></template
      >
    </div>
    <div v-else-if="items" class="file-grid" role="list" aria-label="打印文件">
      <div
        v-for="{
          file,
          use,
          base,
          queued,
          mcp,
          slice,
          spec,
          colors,
          plate,
          path,
        } in filtered.slice(0, limit)"
        :key="file.sha256"
        role="listitem"
      >
        <button
          class="file"
          :title="filename(use)"
          :aria-haspopup="selection ? undefined : 'dialog'"
          :aria-pressed="selection?.includes(file.sha256)"
          :disabled="
            !!selection &&
            selection.length >= 512 &&
            !selection.includes(file.sha256)
          "
          @click="inspect(file, $event)"
        >
          <span class="picture">
            <img
              v-if="base && !unavailable.has(base)"
              :key="base"
              loading="lazy"
              decoding="async"
              alt=""
              :src="base + '/cover'"
              @error="unavailable.add(base)"
            />
            <FileBox v-else aria-hidden="true" />
            <span class="markers" v-if="selection">
              <span class="check" aria-hidden="true"
                ><Check v-if="selection.includes(file.sha256)"
              /></span>
            </span>
            <span v-else class="markers">
              <span v-if="queued" class="queued"
                ><ListOrdered aria-hidden="true" />排队中</span
              >
              <span v-if="!base" class="staged"
                ><Clock3 aria-hidden="true" />暂存中</span
              >
              <span v-if="mcp" class="mcp">MCP</span>
            </span>
          </span>
          <span class="caption">
            <b>{{ displayName(use) }}</b>
            <span class="origin" v-if="use.device.startsWith('@')">
              {{ use.printer.split(" · ").at(-1) }} ·
              {{
                file.durable
                  ? "恢复副本"
                  : file.cachedOriginal
                    ? "原件已缓存"
                    : use.kind === "cached"
                      ? file.cachedParts?.[plate]?.includes("paths")
                        ? "仅预览"
                        : "仅缩略图"
                      : "共享"
              }}
            </span>
            <span
              v-if="path && location === ALL_FILES"
              class="file-path"
              :title="path"
              ><Folder aria-hidden="true" />{{ path }}</span
            >
            <span class="info">
              <span
                :title="
                  slice?.model ? '切片机型 · ' + slice.model : use.printer
                "
                >{{ slice?.model || use.printer }}</span
              >
              <span>{{ bytes(file.size) }}</span>
            </span>
            <span v-if="spec" class="nozzle" :title="'切片喷嘴 · ' + spec">{{
              spec
            }}</span>
            <span
              v-if="
                slice && (slice.seconds || slice.grams != null || colors.length)
              "
              class="estimates"
              :title="'第 ' + plate + ' 盘 · 切片预估'"
            >
              <span v-if="slice.seconds" class="time"
                ><Clock3 aria-hidden="true" />{{
                  compactTime(slice.seconds)
                }}</span
              >
              <span v-if="slice.grams != null">{{ slice.grams }} g</span>
              <span
                v-if="colors.length"
                class="swatches"
                role="list"
                aria-label="切片耗材"
              >
                <span
                  v-for="(f, i) of colors.slice(0, 4)"
                  :key="i"
                  role="listitem"
                  class="swatch"
                  :class="{ unknown: !f.color }"
                  :style="{
                    backgroundColor: f.color ? '#' + f.color : undefined,
                  }"
                  :aria-label="materialTitle(f)"
                  :title="materialTitle(f)"
                ></span>
                <span
                  v-if="colors.length > 4"
                  class="extra"
                  :title="colors.slice(4).map(materialTitle).join('，')"
                  >+{{ colors.length - 4 }}</span
                >
              </span>
            </span>
          </span>
        </button>
      </div>
    </div>
    <button
      v-if="filtered.length > limit"
      class="more"
      @click="limit += pageSize"
    >
      加载更多文件 <ChevronDown />
    </button>
    <FileDialog
      v-if="detail"
      :key="detail.sha256"
      :file="detail"
      :devices="props.devices"
      :offline="offline"
      @create="
        (device, plate) => (draft = { device, plate, sha256: detail!.sha256 })
      "
      :manage="manage"
      :query="query"
      :use="
        matches(detail, filter, device, query) ||
        matches(detail, filter, device, '') ||
        detail.uses[0]
      "
      @close="
        selected = undefined;
        refresh();
      "
      @task="$emit('task', $event)"
    />
    <ReprintDialog
      v-if="draft && target && manage"
      :key="draft.device"
      :device="target"
      :library="draft"
      @added="queued"
      @queue="emit('queue', draft.device, $event)"
      @close="
        draft = undefined;
        refresh();
      "
    />
  </div>
</template>
<style scoped>
.origin {
  display: block;
  color: var(--sub);
  font-size: 12px;
  white-space: nowrap;
  text-overflow: ellipsis;
  overflow: hidden;
}
.library {
  container: files / inline-size;
}
.toolbar,
.filters,
.pickers,
label,
.info,
.markers,
.markers span,
.more,
.notice {
  display: flex;
  align-items: center;
}
.toolbar {
  gap: 12px;
  justify-content: space-between;
  margin-bottom: 18px;
  flex-wrap: wrap;
}
.filters {
  gap: 3px;
  padding: 4px;
  border-radius: 12px;
  background: color-mix(in srgb, var(--line) 62%, var(--bg));
}
.filters button {
  text-align: center;
  font-size: 14px;
  border-radius: 8px;
  padding: 7px 14px;
  color: var(--sub);
  white-space: nowrap;
}
.filters button:hover {
  background: var(--card);
}
.filters button[aria-pressed="true"] {
  background: var(--card);
  color: var(--accent);
  font-weight: 600;
  box-shadow: var(--selection-shadow);
}
.pickers {
  gap: 10px;
  min-width: 0;
}
label {
  min-width: 0;
  border: 1px solid var(--field-line);
  border-radius: 10px;
  background: var(--card);
  color: var(--sub);
}
label:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 16%, transparent);
}
label svg,
.more svg {
  flex: none;
  width: 17px;
  height: 17px;
}
input,
select {
  background: transparent;
  font-size: 14px;
  color: var(--ink);
  min-width: 0;
  width: 100%;
  border: none;
  padding: 9px 0;
  outline: 0;
}
input:focus-visible,
select:focus-visible {
  outline: 0;
}
.picker {
  position: relative;
  width: 145px;
}
select {
  padding-inline: 12px 30px;
  appearance: none;
  cursor: pointer;
  text-overflow: ellipsis;
}
.picker svg {
  position: absolute;
  right: 9px;
  pointer-events: none;
}
.search {
  width: clamp(210px, 25cqi, 300px);
  padding: 0 11px;
  gap: 8px;
}
.file-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(208px, 1fr));
  gap: clamp(12px, 1.6cqi, 20px);
}
.file {
  width: 100%;
  text-align: left;
  overflow: hidden;
  background: var(--card);
  border: 1px solid var(--line);
  box-shadow: var(--elevation);
  border-radius: var(--panel-radius);
}
.file-grid > div {
  min-width: 0;
  container: tile / inline-size;
}
.file {
  display: flex;
  flex-direction: column;
  height: 100%;
}
.picture,
.caption {
  width: 100%;
}
.caption {
  flex: 1;
}
.nozzle,
.estimates {
  color: var(--sub);
  font-size: 12px;
  line-height: 1.5;
  font-variant-numeric: tabular-nums;
}
.nozzle {
  display: block;
  margin-top: 3px;
  overflow-wrap: anywhere;
}
.estimates,
.time,
.swatches {
  display: flex;
  align-items: center;
}
.estimates {
  border-top: 1px solid var(--hairline);
  padding-top: 8px;
  margin-top: auto;
  white-space: nowrap;
  flex-wrap: wrap;
  gap: 5px 12px;
}
.time {
  gap: 4px;
}
.time svg {
  width: 14px;
  height: 14px;
}
.swatches {
  margin-left: auto;
  gap: 3px;
}
.swatch {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--ink) 17%, transparent);
  outline: 1px solid var(--card);
}
.swatch.unknown {
  background: repeating-linear-gradient(
    135deg,
    var(--panel) 0 3px,
    var(--line) 3px 5px
  );
}
.extra {
  font-size: 11px;
}
@container tile (max-width: 224px) {
  .swatches {
    gap: 0;
  }
  .swatch + .swatch {
    margin-left: -2px;
  }
  .extra {
    margin-left: 3px;
  }
  .estimates {
    column-gap: 8px;
  }
}
@container tile (max-width: 203px) {
  .nozzle,
  .estimates {
    font-size: 11px;
  }
  .time svg {
    display: none;
  }
  .swatch {
    width: 12px;
    height: 12px;
  }
}
@container tile (max-width: 165px) {
  .estimates {
    column-gap: 5px;
  }
  .swatch + .swatch {
    margin-left: -3px;
  }
}
.file:hover {
  border-color: var(--field-focus);
  box-shadow: var(--hover-elevation);
}
.file[aria-pressed="true"] {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px var(--accent);
}
.file:disabled {
  opacity: 0.6;
}
.markers .check {
  margin-left: auto;
  width: 23px;
  height: 23px;
  border: 1px solid var(--field-line);
  border-radius: 50%;
  padding: 3px;
  background: var(--card);
}
[aria-pressed="true"] .markers .check {
  color: var(--button-ink);
  border-color: var(--button);
  background: var(--button);
}
.markers .check svg {
  width: 16px;
  height: 16px;
  stroke-width: 3px;
}
.file-path {
  display: block;
  color: var(--sub);
  margin-top: 4px;
  font-size: 12px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.file-path svg {
  width: 13px;
  height: 13px;
  vertical-align: -2px;
  margin-right: 5px;
}
.file:focus-visible {
  outline-offset: 1px;
}
.picture {
  height: clamp(105px, 12.2cqi, 148px);
  position: relative;
  display: grid;
  place-items: center;
  isolation: isolate;
  color: var(--field-focus);
  background: linear-gradient(180deg, var(--panel), var(--card));
}
.picture::before {
  content: "";
  position: absolute;
  inset: 0;
  background: radial-gradient(circle, var(--grid-dot) 0.75px, transparent 1px)
    center / 10px 10px;
  mask-image: radial-gradient(
    ellipse at 50% 52%,
    #000b,
    #0004 75%,
    transparent
  );
  z-index: -1;
}
.picture img {
  width: 86%;
  height: 100%;
  position: absolute;
  inset: 0 7%;
  object-fit: contain;
  padding: 9px 0 3px;
}
.picture > svg {
  height: 39px;
  width: 39px;
  stroke-width: 1.45;
}
.markers {
  position: absolute;
  inset: 9px 9px auto;
  justify-content: space-between;
  gap: 4px;
}
.markers span {
  gap: 4px;
  font-size: 11px;
  line-height: 1.5;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 7px;
}
.markers .queued {
  background: var(--queue-soft);
  color: var(--queue-ink);
}
.markers .staged {
  background: var(--amber);
  color: var(--alert);
}
.markers .mcp {
  margin-left: auto;
  background: var(--accent-soft);
  color: var(--accent);
}
.markers svg {
  width: 13px;
  height: 13px;
}
.caption {
  display: flex;
  flex-direction: column;
  padding: 9px 14px 14px;
}
.caption > :has(+ .estimates) {
  padding-bottom: 10px;
}
.caption b,
.info span:first-child {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.caption b {
  font-size: 14px;
  font-weight: 600;
  line-height: 1.55;
}
.info {
  gap: 6px;
  margin-top: 4px;
  font-size: 12px;
  justify-content: space-between;
  color: var(--sub);
}
.info span:last-child {
  flex-shrink: 0;
}
.empty,
.notice {
  padding: 15px;
  color: var(--sub);
  border-radius: var(--panel-radius);
  background: var(--card);
  border: 1px solid var(--line);
}
.empty {
  display: flex;
  min-height: 190px;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  gap: 7px;
  text-align: center;
}
.empty svg {
  width: 30px;
  height: 30px;
  color: var(--accent);
  margin-bottom: 4px;
}
.empty span {
  font-size: 13px;
}
.notice {
  margin-bottom: 16px;
  gap: 12px;
}
.more,
.empty button,
.notice button {
  color: var(--accent);
  font-weight: 600;
}
.more {
  gap: 5px;
  justify-content: center;
  margin: 16px auto;
  padding: 10px;
}
@media (prefers-reduced-motion: no-preference) {
  .file {
    transition:
      box-shadow 0.15s,
      border-color 0.15s;
  }
  .picture img {
    transition: transform 0.2s;
  }
  .file:hover img {
    transform: scale(1.04);
  }
}
@container files (max-width:775px) {
  .toolbar {
    gap: 10px;
  }
  .filters,
  .pickers {
    width: 100%;
  }
  .filters button {
    flex: 1;
    padding: 7px 3px;
    font-size: 13px;
  }
  .search {
    width: auto;
    flex: 1;
  }
  .picker {
    width: min(36%, 160px);
  }
}
@container files (max-width:485px) {
  .file-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
  }
  .file {
    border-radius: 15px;
  }
  .caption {
    padding: 6px 11px 11px;
  }
  .caption b {
    font-size: 13px;
  }
  .info {
    font-size: 11px;
  }
  .search {
    padding-inline: 8px;
    gap: 6px;
  }
  .filters button {
    font-size: 12px;
  }
  .pickers {
    gap: 7px;
  }
  .markers {
    inset: 6px 6px auto;
  }
  .markers span {
    padding: 2px 5px;
    font-size: 10px;
  }
  .picker select {
    padding-left: 8px;
  }
}
@container files (max-width:310px) {
  .filters button {
    font-size: 11px;
  }
  .file-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
