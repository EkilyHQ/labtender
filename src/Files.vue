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
  Upload,
  Pin,
  PinOff,
  ChevronDown,
  ChevronRight,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  ArrowDownAZ,
  Trash2,
  LayoutGrid,
  List,
  FolderPlus,
  CheckCheck,
  FolderInput,
  Pencil,
  ArchiveRestore,
  Download,
  X,
  SquareArrowOutUpRight,
  Ellipsis,
  Check,
  Folder,
  File,
  FileBox,
  Box,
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
  matchesMesh,
  meshLabel,
  backupLabel,
  type SlicedFile,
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
import { AccessChanged, readViews, syncText } from "./viewCache";
import FileTabs from "./FileTabs.vue";
import StudioPhotos from "./StudioPhotos.vue";
import { useExplorer } from "./useExplorer";
import {
  folderPath,
  type Entry,
  type Pane,
  type Organization,
} from "./fileFolders";
import FileDialog from "./FileDialog.vue";
import type { Device, PrintQueue } from "./devices";
import ReprintDialog from "./ReprintDialog.vue";
import { maxFile } from "./jobUpload";
import CacheSettings, { type CacheStats } from "./CacheSettings.vue";
const props = defineProps<{
  initialTrash?: boolean;
  offline: boolean;
  manage: boolean;
  devices: Device[];
  connections: string;
}>();
const emit = defineEmits<{
  dataset: [];
  task: [target: TaskTarget];
  queue: [id: string, queue: PrintQueue];
}>();
const cache = shallowRef<CacheStats>();
const draft = ref<{
  device: string;
  sha256: string;
  plate: number;
  sliced?: SlicedFile;
  projectName?: string;
}>();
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
  () => {
    if (busy.value) reloadPending = true;
    else refresh();
  },
);
const items = shallowRef<PrintFile[]>();
const memory = ref(false),
  syncNote = ref("");
const busy = ref(false),
  error = ref(""),
  query = ref(""),
  filter = ref(""),
  source = ref(""),
  mesh = ref(""),
  device = ref("");
const selected = ref<string>();
const pageSize = 24;
const organization = shallowRef<Organization>();
const location = ref(0);
const pane = ref<Pane>(props.initialTrash ? "trash" : "studio");
const sort = ref("recent");
const grid = ref(true);
const feedback = ref("");
const album = ref<InstanceType<typeof StudioPhotos>>();
const trash = computed(() => pane.value === "trash");
const byId = computed(
  () => new Map((organization.value?.folders ?? []).map((f) => [f.id, f])),
);
const trail = computed(() => folderPath(byId.value, location.value));
const backStack = ref<number[]>([]),
  forwardStack = ref<number[]>([]);
const searching = computed(
  () =>
    !!(
      query.value.trim() ||
      device.value ||
      mesh.value ||
      source.value ||
      filter.value
    ),
);
const all = computed(() => !!(searching.value || pane.value !== "studio"));
function hidden(id: number) {
  return folderPath(byId.value, id).some(
    (f) => organization.value?.hidden?.[f.id],
  );
}
const children = computed(() => {
  const result = [];
  if (
    !organization.value ||
    source.value ||
    mesh.value ||
    device.value ||
    filter.value
  )
    return [];
  const counts = new Map<number, number>();
  for (const f of items.value ?? []) {
    const id = organization.value.placements[f.sha256] ?? 0;
    if (!organization.value.trash?.[f.sha256])
      counts.set(id, (counts.get(id) ?? 0) + 1);
  }
  for (const folder of byId.value.values()) {
    if (
      trash.value ? !organization.value.hidden?.[folder.id] : hidden(folder.id)
    )
      continue;
    if (query.value.trim()) {
      if (
        !folder.name
          .toLocaleLowerCase()
          .includes(query.value.trim().toLocaleLowerCase())
      )
        continue;
    } else if (!trash.value && folder.parent !== location.value) continue;
    const directories = [...byId.value.values()].filter(
      (f) => f.parent === folder.id && !organization.value?.hidden?.[f.id],
    ).length;
    const files = counts.get(folder.id) ?? 0;
    result.push({
      folder,
      key: "folder-" + folder.id,
      name: folder.name,
      directories,
      files,
    });
  }
  return result.sort((a, b) =>
    sort.value === "size"
      ? b.files - a.files
      : a.name.localeCompare(b.name, "zh", { numeric: true }),
  );
});
function enter(id: number, record = true) {
  if (record && location.value !== id) {
    backStack.value.push(location.value);
    forwardStack.value = [];
  }
  location.value = byId.value.has(id) && !hidden(id) ? id : 0;
  pane.value = "studio";
  reset();
  clear();
}
function navigate(back: boolean) {
  const from = back ? backStack : forwardStack,
    to = back ? forwardStack : backStack;
  const id = from.value.pop();
  if (id !== undefined) {
    to.value.push(location.value);
    enter(id, false);
  }
}
function switchPane(id: Pane) {
  pane.value = id;
  location.value = 0;
  backStack.value = [];
  forwardStack.value = [];
  reset();
  clear();
}
function openItem(e: Entry) {
  if (e.folder) enter(e.folder.id);
  else if (!memory.value) {
    selected.value = e.key;
    visited(e.key);
  }
}
function gridView(enabled: boolean) {
  grid.value = enabled;
  try {
    localStorage.setItem("labtender.fileGrid", enabled ? "grid" : "list");
  } catch {}
}
try {
  grid.value = localStorage.getItem("labtender.fileGrid") !== "list";
} catch {}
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
  if (
    !data ||
    (location.value > 0 &&
      (!byId.value.has(location.value) || hidden(location.value)))
  )
    location.value = 0;
  if (!data && pane.value !== "studio") switchPane("studio");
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
let timer: number, progressTimer: number;
const detecting = computed(() => items.value?.some((f) => f.meshPending));
function scheduleCheck() {
  clearTimeout(progressTimer);
  if (detecting.value && !controller.signal.aborted)
    progressTimer = window.setTimeout(refresh, 3500);
}
const picker = ref<HTMLInputElement>();
const uploading = ref("");
const results = ref<string[]>([]);
let reloadPending = false;
async function importFiles() {
  const input = picker.value;
  if (!input?.files?.length || uploading.value || !props.manage || trash.value)
    return;
  const files = Array.from(input.files);
  input.value = "";
  const parent = location.value;
  results.value = [];
  for (const [index, file] of files.entries()) {
    if (
      controller.signal.aborted ||
      !props.manage ||
      memory.value ||
      props.offline
    )
      break;
    uploading.value =
      "正在上传 " + (index + 1) + "/" + files.length + " · " + file.name;
    try {
      if (!file.size || file.size > maxFile)
        throw Error("文件为空或超过 24 MiB");
      const response = await fetch("/manage/files/upload?folder=" + parent, {
        method: "POST",
        headers: {
          "Content-Type": "application/octet-stream",
          "X-Labtender": "manage",
          "X-Labtender-Filename": encodeURIComponent(file.name),
        },
        body: file,
        signal: controller.signal,
      });
      if (response.status === 403) throw Error("没有上传权限");
      const data = await response.json().catch(() => null);
      if (!response.ok || typeof data?.added !== "boolean")
        throw Error(
          typeof data?.detail === "string"
            ? data.detail
            : "未能确认上传结果，请刷新查看",
        );
      results.value.push(
        file.name +
          " · " +
          (!data.added
            ? "已存在，保留原位置"
            : data.attachment
              ? "已保存文件"
              : data.project
                ? "已保存未切片模型"
                : "已保存切片"),
      );
    } catch (e) {
      if (controller.signal.aborted) return;
      results.value.push(
        file.name +
          " · " +
          (e instanceof Error && !(e instanceof TypeError)
            ? e.message
            : "连接中断，请刷新核对"),
      );
    }
  }
  uploading.value = "";
  if (busy.value) reloadPending = true;
  else await load();
}
async function load(force = false) {
  if (busy.value) return;
  busy.value = true;
  try {
    for await (const view of readViews(
      "/api/v1/files",
      controller.signal,
      !items.value,
      force,
    )) {
      const { data } = view;
      if (
        !Array.isArray(data.items) ||
        data.items.some(
          (f: PrintFile) =>
            typeof f?.sha256 !== "string" ||
            !Array.isArray(f.uses) ||
            !f.uses.length,
        )
      )
        throw Error();
      if (
        items.value &&
        view.refreshing &&
        !view.memory &&
        !data.sync?.denied &&
        !data.sync?.snapshots &&
        data.partial
      ) {
        // A cold server can reply with just its own files while the peer
        // loads. Keep the known directory, including the current filter.
        memory.value = true;
        syncNote.value ||= "上次的文件目录 · 后台更新中";
        continue;
      }
      view.remember?.();
      if (props.manage) updateFolders(data.organization);
      cache.value = props.manage ? data.cache : undefined;
      memory.value = view.memory;
      syncNote.value = syncText(
        view.memory ? { oldest: view.snapshot, refreshing: 1 } : data.sync,
      );
      error.value =
        data.partial && !syncNote.value
          ? "部分主机的文件未同步，列表可能包含上次同步的记录"
          : data.error
            ? "部分任务尚未同步"
            : "";
      items.value = data.items;
      if (selected.value && !detail.value) selected.value = undefined;
    }
  } catch (cause) {
    if (cause instanceof AccessChanged) {
      items.value = undefined;
      cache.value = undefined;
      updateFolders();
      selected.value = undefined;
    }
    if (!controller.signal.aborted) {
      syncNote.value = "";
      memory.value = true;
      clear();
      error.value = items.value
        ? "文件列表未更新，当前只读"
        : "暂时无法读取文件列表";
    }
  } finally {
    busy.value = false;
    if (reloadPending) {
      reloadPending = false;
      void load();
    } else scheduleCheck();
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
  clearTimeout(progressTimer);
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
watch([filter, source, query, device, location, mesh, pane], () => {
  limit.value = pageSize;
  clear();
  feedback.value = "";
});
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
    const id = file.sha256;
    if (
      trash.value
        ? !organization.value?.trash?.[id]
        : !!organization.value?.trash?.[id] || hidden(folder)
    )
      continue;
    if (!all.value && folder !== location.value) continue;
    const alias = organization.value?.names?.[id];
    const path = folderNames.value.get(folder);
    const search = [path, alias].some((v) =>
      v?.toLowerCase().includes(query.value.trim().toLowerCase()),
    )
      ? ""
      : query.value;
    const use = matches(
      file,
      filter.value,
      device.value,
      search,
      mesh.value,
      source.value,
    );
    if (!use) continue;
    const plate =
      findPlate(file, use, query.value, mesh.value) ??
      plateNumbers(use).find((n) => matchesMesh(file, n, mesh.value))!;
    // A staged upload can include plates without a stored preview.
    const stored =
      use.kind !== "staged"
        ? use
        : (file.uses.filter(isStored).find((u) => u.plate === plate) ??
          stagedPreview(file, plate));
    const base = stored ? preview(file, stored) : "";
    const queued = file.uses.some((u) => u.kind === "queue");
    const mcp = source.value
      ? use.source === "mcp"
      : file.uses.some((u) => u.source === "mcp");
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
      alias,
      path: path ?? "工作室文件",
      stamp: trash.value ? organization.value?.trash?.[id] : use.at,
    });
  }
  return results.sort((a, b) =>
    sort.value === "name"
      ? (a.alias || filename(a.use)).localeCompare(
          b.alias || filename(b.use),
          "zh",
          { numeric: true },
        )
      : sort.value === "size"
        ? b.file.size - a.file.size
        : sort.value === "oldest"
          ? (a.stamp ?? 0) - (b.stamp ?? 0)
          : (b.stamp ?? 0) - (a.stamp ?? 0),
  );
});
const total = computed(() =>
  bytes(filtered.value.reduce((n, item) => n + item.file.size, 0)),
);
const pins = computed(
  () => new Set(trash.value ? [] : organization.value?.pins),
);
const groups = computed(() => {
  const pinned = {
    pinned: true,
    dirs: [] as typeof children.value,
    files: [] as typeof filtered.value,
  };
  const regular = {
    pinned: false,
    dirs: [] as typeof children.value,
    files: [] as typeof filtered.value,
  };
  const group = (key: string) => (pins.value.has(key) ? pinned : regular);
  for (const dir of children.value) group(dir.key).dirs.push(dir);
  for (const row of filtered.value) group(row.file.sha256).files.push(row);
  return [pinned, regular].filter((g) => g.dirs.length || g.files.length);
});
const shown = computed(() => {
  let remaining = limit.value;
  return groups.value
    .map((g) => {
      const files = g.files.slice(0, remaining);
      remaining -= files.length;
      return { ...g, files };
    })
    .filter((g) => g.files.length || g.dirs.length);
});
const entries = computed(() =>
  groups.value.flatMap((g) => [
    ...g.dirs,
    // The explorer supplies drag, context menus, shift/select all and keyboard
    // commands. Directory-only rows have no live file reference.
    ...g.files
      .filter((r) => !r.file.snapshotOnly)
      .map((r) => ({
        key: r.file.sha256,
        name: r.alias || filename(r.use),
        plate: r.plate,
        size: r.file.size,
      })),
  ]),
);
const {
  editor,
  selection,
  multi,
  menu,
  chosen,
  dragTarget,
  downloading,
  reset: clear,
  clicked,
  dbl,
  command,
  startDrag,
  over,
  drop,
  endDrag,
  context,
  openChosen,
  bundle,
  downloaded,
  visited,
} = useExplorer(
  entries,
  () => props.manage && !!organization.value && !memory.value && !props.offline,
  openItem,
  () => trash.value,
  feedback,
  controller.signal,
);
const unpin = computed(() => chosen.value.every((e) => pins.value.has(e.key)));
const single = computed(() =>
  chosen.value.length === 1 ? chosen.value[0] : undefined,
);
const onlyFiles = computed(
  () => chosen.value.length && !chosen.value.some((e) => e.folder),
);
function selectAll() {
  selection.value = entries.value.map((e) => e.key).slice(0, 512);
  multi.value = true;
}
function reset() {
  query.value = device.value = filter.value = source.value = mesh.value = "";
}
function retry() {
  feedback.value = "";
  album.value?.refresh();
  unavailable.value.clear();
  load(true);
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
    <CacheSettings v-if="manage" class="push" :stats="cache" @changed="retry" />
    <template v-if="manage && !trash">
      <input hidden ref="picker" type="file" multiple @change="importFiles" />
      <button
        type="button"
        class="import-files"
        aria-label="上传文件"
        title="上传任意类型文件到当前目录，每个文件最大 24 MiB"
        :disabled="!!uploading || offline || memory"
        @click="picker?.click()"
      >
        <Upload /><span>上传文件</span>
      </button>
    </template>
    <button
      class="icon"
      :class="{ push: !manage }"
      type="button"
      :disabled="busy"
      aria-label="刷新文件"
      @click="retry"
    >
      <RefreshCw :class="{ spin: busy }" />
    </button>
  </div>
  <div class="library" :class="{ rows: !grid, trash }">
    <FileTabs
      v-if="manage"
      :pane="pane"
      @select="(id) => (id === 'dataset' ? emit('dataset') : switchPane(id))"
    />
    <div v-if="uploading || results.length" class="import-status" role="status">
      <button v-if="!uploading" aria-label="关闭上传结果" @click="results = []">
        <X />
      </button>
      <div v-if="uploading">{{ uploading }}</div>
      <div v-for="(result, index) in results" :key="index">{{ result }}</div>
    </div>
    <div class="file-browser">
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
          <label class="picker source-filter">
            <select v-model="source" aria-label="上传来源">
              <option value="">上传来源</option>
              <option value="web">网页上传</option>
              <option value="mcp">MCP 上传</option></select
            ><ChevronDown aria-hidden="true" />
          </label>
          <label class="picker mesh-filter">
            <select v-model="mesh" aria-label="筛选网格">
              <option value="">网格状态</option>
              <option value="yes">有网格</option>
              <option value="no">无网格</option>
              <option value="unknown">尚未确认</option></select
            ><ChevronDown aria-hidden="true" />
          </label>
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
      <div v-if="syncNote && !error && !offline" class="notice" role="status">
        {{ syncNote }}
        <button v-if="!busy" type="button" @click="retry">刷新</button>
      </div>
      <div class="notice" v-if="error || offline" role="alert">
        {{ error || "看板连接中断，正在重新连接…"
        }}<button type="button" :disabled="busy" @click="retry">重试</button>
      </div>
      <div v-if="trash && organization?.deferred" class="notice" role="status">
        {{ organization.deferred }} 个到期的 3MF 文件仍有任务使用，已暂缓清理。
      </div>
      <div v-if="feedback" class="notice" role="alert">
        {{ feedback }} <button @click="feedback = ''">关闭</button>
      </div>
      <template v-if="manage && organization">
        <FileFolders
          ref="editor"
          :data="organization"
          :location="location"
          :offline="offline || memory"
          @done="clear"
          @changed="updateFolders"
          @error="feedback = $event"
          @refresh="retry"
        />
        <div class="directory">
          <nav class="crumbs" aria-label="文件夹路径" v-if="pane === 'studio'">
            <button
              title="返回"
              aria-label="返回上一个文件夹"
              :disabled="!backStack.length"
              @click="navigate(true)"
            >
              <ArrowLeft />
            </button>
            <button
              title="前进"
              aria-label="前进"
              :disabled="!forwardStack.length"
              @click="navigate(false)"
            >
              <ArrowRight />
            </button>
            <button
              v-if="location"
              aria-label="上一级"
              @click="enter(trail.at(-1)?.parent || 0)"
            >
              <ArrowUp />
            </button>
            <button
              class="part"
              :class="{ drop: dragTarget === 0 }"
              @dragover="over(0, $event)"
              @drop="drop(0, $event)"
              @click="enter(0)"
            >
              <FolderOpen />工作室文件
            </button>
            <template v-if="!searching">
              <template v-for="dir in trail" :key="dir.id"
                ><ChevronRight /><button
                  class="part"
                  :class="{ drop: dragTarget === dir.id }"
                  @dragover="over(dir.id, $event)"
                  @drop="drop(dir.id, $event)"
                  @click="enter(dir.id)"
                >
                  {{ dir.name }}
                </button></template
              >
            </template>
            <template v-else
              ><ChevronRight /><span>所有目录</span
              ><button class="part" @click="reset" aria-label="清除文件筛选">
                <X /></button
            ></template>
          </nav>
          <div v-else class="aside-note">
            模型与切片保留 30 天，使用中的项目暂不清理
          </div>
          <div class="actions">
            <button
              v-if="trash"
              class="warn"
              :disabled="
                memory ||
                offline ||
                (!Object.keys(organization.trash ?? {}).length &&
                  !Object.keys(organization.hidden ?? {}).length)
              "
              @click="command('empty', [])"
            >
              清空文件
            </button>
            <button
              v-if="pane === 'studio'"
              class="new-folder"
              :disabled="memory || offline"
              @click="command('create')"
            >
              <FolderPlus />新建文件夹
            </button>
            <button
              :aria-pressed="multi"
              :disabled="memory || offline || (!multi && !entries.length)"
              @click="
                multi
                  ? clear()
                  : ((multi = true), (selection = selection || []))
              "
              aria-label="选择文件"
            >
              <CheckCheck />{{ multi ? "取消选择" : "选择" }}
            </button>
            <label class="sort"
              ><ArrowDownAZ /><select v-model="sort" aria-label="排序方式">
                <option value="recent">最新优先</option>
                <option value="oldest">最早优先</option>
                <option value="name">名称</option>
                <option value="size">大小</option>
              </select></label
            >
            <div class="modes">
              <button
                :aria-pressed="grid"
                aria-label="网格视图"
                @click="gridView(true)"
              >
                <LayoutGrid /></button
              ><button
                :aria-pressed="!grid"
                aria-label="列表视图"
                @click="gridView(false)"
              >
                <List />
              </button>
            </div>
          </div>
        </div>
        <Teleport to=".shell">
          <div class="selected-items actions" v-if="multi || chosen.length">
            <b>已选 {{ chosen.length }} 项</b>
            <button @click="selectAll" :disabled="!entries.length">
              {{ entries.length > 512 ? "选择前 512 项" : "全选" }}
            </button>
            <template v-if="!trash">
              <button v-if="single" @click="openChosen">
                <SquareArrowOutUpRight />打开
              </button>
              <button
                v-if="chosen.length"
                :disabled="offline"
                @click="command(unpin ? 'unpin' : 'pin')"
              >
                <PinOff v-if="unpin" /><Pin v-else />{{
                  unpin ? "取消置顶" : "置顶"
                }}
              </button>
              <button
                v-if="single"
                @click="command(single.folder ? 'edit' : 'rename')"
              >
                <Pencil />重命名
              </button>
              <button :disabled="!chosen.length" @click="command('move')">
                <FolderInput />移动到
              </button>
              <button v-if="onlyFiles" :disabled="downloading" @click="bundle">
                <Download />打包下载
              </button>
              <button
                class="warn"
                :disabled="!chosen.length"
                @click="command('trash')"
              >
                <Trash2 />移入回收站
              </button>
            </template>
            <button
              v-else
              :disabled="!chosen.length"
              @click="command('restore')"
            >
              <ArchiveRestore />恢复
            </button>
            <button
              v-if="trash"
              class="warn"
              :disabled="!chosen.length"
              @click="command('purge')"
            >
              <Trash2 />永久删除
            </button>
            <button class="push" aria-label="取消选择" @click="clear">
              <X />
            </button>
          </div>
          <div
            v-if="menu"
            class="file-menu"
            role="menu"
            :style="{ left: menu.x + 'px', top: menu.y + 'px' }"
          >
            <template v-if="!trash">
              <button v-if="single" role="menuitem" @click="openChosen">
                <FolderOpen />打开
              </button>
              <button
                role="menuitem"
                v-if="chosen.length"
                :disabled="offline"
                @click="command(unpin ? 'unpin' : 'pin')"
              >
                <PinOff v-if="unpin" /><Pin v-else />{{
                  unpin ? "取消置顶" : "置顶"
                }}
              </button>
              <button
                v-if="single"
                role="menuitem"
                @click="command(single.folder ? 'edit' : 'rename')"
              >
                <Pencil />重命名
              </button>
              <button role="menuitem" @click="command('move')">
                <FolderInput />移动到
              </button>
              <button
                v-if="onlyFiles"
                role="menuitem"
                :disabled="downloading"
                @click="bundle"
              >
                <Download />打包下载
              </button>
              <button class="warn" role="menuitem" @click="command('trash')">
                <Trash2 />移入回收站
              </button>
            </template>
            <template v-else>
              <button role="menuitem" @click="command('restore')">
                <ArchiveRestore />恢复
              </button>
              <button class="warn" role="menuitem" @click="command('purge')">
                <Trash2 />永久删除
              </button>
            </template>
          </div>
        </Teleport>
      </template>
      <div v-if="!items && busy" role="status" class="empty">
        <LoaderCircle class="spin" />正在读取文件…
      </div>
      <div
        v-else-if="items && !filtered.length && !children.length"
        role="status"
        class="empty"
      >
        <FolderOpen aria-hidden="true" /><template v-if="mesh && detecting"
          >正在检测模型网格…</template
        ><template v-else-if="filter || device || query || mesh || source"
          >没有符合条件的文件<button @click="reset">清除筛选</button></template
        ><template v-else-if="trash">回收站中没有模型或切片</template>
        <template v-else-if="location > 0"
          >此文件夹中还没有文件
          <button @click="enter(0)">返回工作室文件</button></template
        >
        <template v-else
          >暂无文件<span
            >保存的模型、归档文件和排队中的切片会显示在这里</span
          ></template
        >
      </div>
      <div
        v-for="group in shown"
        :key="String(group.pinned)"
        :class="{
          'pin-group': group.pinned,
          mixed: group.files.length && group.dirs.length,
        }"
      >
        <div class="folder-grid" v-if="group.dirs.length" aria-label="子文件夹">
          <div
            class="folder-tile"
            v-for="item in group.dirs"
            :key="item.key"
            :class="{
              chosen: selection?.includes(item.key),
              drop: dragTarget === item.folder.id,
            }"
            @dragover="over(item.folder.id, $event)"
            @dragleave="dragTarget = undefined"
            @drop="drop(item.folder.id, $event)"
            @contextmenu="context(item.key, $event)"
          >
            <button
              class="folder-open"
              :draggable="!memory && !offline && !trash"
              @dragstart="startDrag(item.key, $event)"
              @dragend="endDrag"
              :aria-pressed="!!selection?.includes(item.key)"
              @click="clicked(item.key, $event)"
              @dblclick="dbl(item.key)"
            >
              <Folder /><span
                ><b
                  ><Pin
                    v-if="group.pinned"
                    class="pin-icon"
                    aria-label="已置顶"
                  />{{ item.name }}</b
                ><small v-if="all">{{
                  folderNames.get(item.folder.parent) || "工作室文件"
                }}</small>
                <small v-else
                  >{{ item.directories ? item.directories + " 个文件夹 · " : ""
                  }}{{ item.files }} 个文件</small
                ></span
              >
            </button>
            <button
              class="edit-dir"
              v-if="!trash"
              :aria-label="'编辑文件夹 ' + item.name"
              @click="command('edit', [item])"
            >
              <Ellipsis />
            </button>
            <button
              class="edit-dir"
              v-else
              :aria-label="'恢复 ' + item.name"
              @click="command('restore', [item])"
            >
              <ArchiveRestore />
            </button>
          </div>
        </div>
        <div
          v-if="group.files.length"
          class="file-grid"
          role="list"
          aria-label="打印文件"
        >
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
              alias,
              stamp,
              path,
            } in group.files"
            :key="file.sha256"
            role="listitem"
          >
            <button
              class="file"
              :title="alias || filename(use)"
              :draggable="
                manage &&
                !!organization &&
                !trash &&
                !memory &&
                !offline &&
                !file.snapshotOnly
              "
              @dragstart="startDrag(file.sha256, $event)"
              @dragend="endDrag"
              @contextmenu="!file.snapshotOnly && context(file.sha256, $event)"
              :aria-haspopup="selection ? undefined : 'dialog'"
              :aria-pressed="selection?.includes(file.sha256)"
              :disabled="
                memory ||
                (file.snapshotOnly && (trash || !!selection)) ||
                (!!selection &&
                  selection.length >= 512 &&
                  !selection.includes(file.sha256))
              "
              @click="
                file.snapshotOnly
                  ? openItem({ key: file.sha256, name: filename(use) })
                  : clicked(file.sha256, $event)
              "
              @dblclick="dbl(file.sha256)"
            >
              <span class="picture">
                <img
                  v-if="
                    !file.attachment &&
                    base &&
                    (!memory ||
                      file.cachedOriginal ||
                      file.cachedParts?.[plate]?.includes('cover') ||
                      file.uses.some((u) => !u.device.startsWith('@'))) &&
                    (!file.snapshotOnly ||
                      file.cachedOriginal ||
                      file.cachedParts?.[plate]?.includes('cover')) &&
                    !(file.project && /\.stl$/i.test(use.filename)) &&
                    !unavailable.has(base)
                  "
                  :key="base"
                  :draggable="false"
                  loading="lazy"
                  decoding="async"
                  alt=""
                  :src="base + '/cover'"
                  @error="unavailable.add(base)"
                />
                <File v-else-if="file.attachment" aria-hidden="true" />
                <FileBox v-else aria-hidden="true" />
                <span
                  v-if="!file.attachment"
                  class="mesh-state"
                  :class="{ positive: file.mesh?.[plate] === true }"
                >
                  <LoaderCircle
                    v-if="file.mesh?.[plate] == null && file.meshPending"
                    class="spin"
                    aria-hidden="true"
                  />
                  <Box v-else aria-hidden="true" />{{ meshLabel(file, plate) }}
                </span>
                <span
                  class="markers"
                  v-if="selection && (multi || selection.includes(file.sha256))"
                >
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
                  <span v-if="file.project" class="queued">未切片</span
                  ><span v-if="mcp" class="mcp">MCP</span>
                </span>
              </span>
              <span class="caption">
                <b
                  ><Pin
                    v-if="group.pinned"
                    class="pin-icon"
                    aria-label="已置顶"
                  />{{ alias || displayName(use) }}</b
                >
                <span v-if="!grid && !file.attachment" class="mesh-row">{{
                  meshLabel(file, plate)
                }}</span>
                <span v-if="!grid" class="origin moment">{{
                  stamp && stamp > 1
                    ? new Date(stamp * 1000).toLocaleString("zh-CN", {
                        month: "2-digit",
                        day: "2-digit",
                        hour: "2-digit",
                        minute: "2-digit",
                      })
                    : "—"
                }}</span>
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
                            : file.snapshotOnly &&
                                !file.cachedParts?.[plate]?.length
                              ? "目录快照"
                              : "仅缩略图"
                          : "共享"
                  }}
                </span>
                <span v-if="path && all" class="file-path" :title="path"
                  ><Folder aria-hidden="true" />{{ path }}</span
                >
                <span
                  v-if="file.backup"
                  class="origin backup"
                  :title="
                    [
                      ...file.backup.hosts,
                      file.backup.pending
                        ? file.backup.pending + ' 台主机待核实'
                        : '',
                    ]
                      .filter(Boolean)
                      .join(' · ')
                  "
                >
                  {{ backupLabel(file) }}
                </span>
                <span class="info">
                  <span
                    :title="
                      slice?.model ? '切片机型 · ' + slice.model : use.printer
                    "
                    >{{ slice?.model || use.printer }}</span
                  >
                  <span>{{ bytes(file.size) }}</span>
                </span>
                <span
                  v-if="spec"
                  class="nozzle"
                  :title="'切片喷嘴 · ' + spec"
                  >{{ spec }}</span
                >
                <span
                  v-if="
                    slice &&
                    (slice.seconds || slice.grams != null || colors.length)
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
      </div>
      <button
        v-if="filtered.length > limit"
        class="more"
        @click="limit += pageSize"
      >
        加载更多文件 <ChevronDown />
      </button>
      <StudioPhotos
        v-if="manage && trash"
        key="trash"
        ref="album"
        mode="trash"
        :connections="connections"
      />
      <FileDialog
        v-if="detail"
        :alias="organization?.names?.[detail.sha256]"
        @downloaded="downloaded([detail!.sha256])"
        :key="detail.sha256"
        :file="detail"
        :devices="props.devices"
        :offline="offline || memory || !!detail.snapshotOnly"
        :mesh-filter="mesh"
        @detected="refresh"
        @resliced="
          (device, sliced) =>
            (draft = {
              device,
              plate: sliced.plate,
              sha256: detail!.sha256,
              sliced,
            })
        "
        @create="
          (device, plate) =>
            (draft = {
              device,
              plate,
              sha256: detail!.sha256,
              projectName: detail!.project
                ? detail!.uses[0].filename
                : undefined,
            })
        "
        :manage="manage"
        :query="query"
        :use="
          matches(detail, filter, device, query, mesh, source) ||
          matches(detail, filter, device, '', mesh, source) ||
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
        :library="draft.sliced ? undefined : draft"
        :sliced="draft.sliced"
        @added="queued"
        @queue="emit('queue', draft.device, $event)"
        @close="
          draft = undefined;
          refresh();
        "
      />
    </div>
  </div>
</template>
<style scoped>
.import-files {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border-radius: 10px;
  background: var(--accent);
  color: white;
  height: 36px;
  padding: 0 13px;
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
}
.import-files:disabled {
  opacity: 0.55;
}
.import-files svg,
.import-status svg {
  width: 17px;
  height: 17px;
}
.import-status {
  padding: 12px 14px;
  margin-bottom: 14px;
  background: var(--accent-soft);
  color: var(--ink);
  border-radius: 12px;
  overflow-wrap: anywhere;
  max-height: 150px;
  overflow: auto;
  font-size: 13px;
  line-height: 1.65;
}
.import-status button {
  float: right;
  color: var(--sub);
}
@media (max-width: 600px) {
  .import-files {
    width: 36px;
    padding: 0;
    flex: none;
  }
  .import-files span {
    display: none;
  }
}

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
.picker.source-filter,
.picker.mesh-filter {
  width: 111px;
}
.mesh-state {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  position: absolute;
  bottom: 7px;
  right: 8px;
  font-size: 11px;
  font-weight: 550;
  padding: 3px 6px;
  border-radius: 7px;
  color: var(--sub);
  background: color-mix(in srgb, var(--card) 92%, transparent);
  border: 1px solid var(--hairline);
}
.mesh-state.positive {
  color: var(--accent);
  background: color-mix(in srgb, var(--accent-soft) 94%, var(--card));
  border-color: color-mix(in srgb, var(--accent) 14%, transparent);
}
.mesh-state svg {
  width: 13px;
  height: 13px;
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
.library.trash .empty {
  min-height: 130px;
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
@container files (max-width:845px) {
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
@container files (max-width:620px) {
  .pickers {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 6px;
  }
  .pickers .picker {
    width: 100%;
  }
  .pickers .search {
    grid-column: 1/-1;
  }
  .picker select {
    font-size: 13px;
    padding-left: 6px;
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
  .markers {
    inset: 6px 6px auto;
  }
  .markers span {
    padding: 2px 5px;
    font-size: 10px;
  }
  .mesh-state {
    font-size: 10px;
    padding: 2px 5px;
    bottom: 4px;
    right: 5px;
  }
  .picker select {
    padding-left: 8px;
  }
}
@container files (max-width:335px) {
  .picker select {
    padding-inline: 5px 18px;
    font-size: 12px;
  }
  .picker svg {
    right: 3px;
    width: 13px;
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
.directory,
.actions,
.actions button,
.crumbs,
.crumbs button,
.modes,
.sort,
.folder-open,
.folder-tile,
.edit-dir,
.file-menu button {
  display: flex;
  align-items: center;
  gap: 7px;
}
.actions svg,
.file-menu svg,
.crumbs button svg {
  width: 16px;
  height: 16px;
}
.toolbar {
  margin-bottom: 14px;
}
.directory {
  justify-content: space-between;
  flex-wrap: wrap;
  margin-bottom: 15px;
  gap: 12px;
  font-size: 13px;
}
.crumbs {
  min-width: 0;
  max-width: 100%;
  gap: 3px;
  flex-wrap: wrap;
  color: var(--sub);
}
.crumbs > svg {
  width: 14px;
  height: 14px;
}
.crumbs button {
  font-size: 13px;
  border-radius: 8px;
  padding: 6px;
  min-width: 0;
  max-width: min(240px, 100%);
  overflow-wrap: anywhere;
}
.crumbs button.part {
  color: var(--ink);
  font-weight: 550;
}
.crumbs button:not(:last-child) {
  color: var(--sub);
}
.crumbs button:disabled {
  opacity: 0.36;
}
.crumbs button:enabled:hover,
.actions button:enabled:hover,
.actions button[aria-pressed="true"],
.edit-dir:hover,
.file-menu button:hover {
  background: var(--accent-soft);
  color: var(--accent);
}
.actions {
  gap: 6px;
  flex-wrap: wrap;
}
.actions button,
.edit-dir,
.file-menu button {
  font-size: 13px;
  padding: 8px 10px;
  font-weight: 550;
  color: var(--sub);
  border-radius: 9px;
  white-space: nowrap;
}
.actions .new-folder {
  color: var(--accent);
}
.actions .warn,
.file-menu .warn {
  color: var(--danger);
}
.sort {
  padding-inline: 8px 3px;
  gap: 3px;
  font-size: 13px;
}
.sort select {
  padding: 7px 0;
  font-size: 13px;
  cursor: pointer;
}
.modes {
  gap: 1px;
  background: color-mix(in srgb, var(--line) 62%, var(--bg));
  border-radius: 10px;
  padding: 3px;
}
.modes button {
  padding: 6px;
  border-radius: 8px;
}
.modes button[aria-pressed="true"] {
  background: var(--card);
  box-shadow: var(--selection-shadow);
}
.selected-items,
.file-menu {
  z-index: 12;
  position: fixed;
  border: 1px solid var(--field-line);
  background: var(--card);
  box-shadow:
    0 9px 34px #0e224424,
    0 2px 5px #0e224410;
  border-radius: 16px;
  font-size: 13px;
}
.selected-items {
  bottom: max(18px, env(safe-area-inset-bottom));
  width: max-content;
  max-width: calc(100% - 28px);
  left: 50%;
  transform: translateX(-50%);
  padding: 8px 10px;
}
.selected-items b {
  color: var(--accent);
  padding: 0 10px;
}
.pin-icon {
  display: inline-block;
  width: 14px;
  height: 14px;
  color: var(--accent);
  fill: var(--accent-soft);
  margin-right: 5px;
  vertical-align: -1px;
  transform: rotate(30deg);
}
.pin-group {
  margin-bottom: 16px;
}
.rows .pin-group {
  margin-bottom: 5px;
}
.pin-group .folder-grid:last-child {
  margin-bottom: 0;
}
@container files (min-width: 486px) {
  .library:not(.rows) .pin-group.mixed {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(208px, 1fr));
    gap: clamp(12px, 1.6cqi, 20px);
  }
  .library:not(.rows) .pin-group.mixed :is(.file-grid, .folder-grid) {
    display: contents;
  }
  .library:not(.rows) .pin-group.mixed .folder-open {
    align-self: stretch;
  }
}
.file-menu {
  max-height: calc(100dvh - 12px);
  overflow-y: auto;
  width: 181px;
  padding: 6px;
}
.file-menu button {
  width: 100%;
  font-size: 14px;
  padding: 10px;
}
.folder-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(208px, 1fr));
  gap: clamp(12px, 1.6cqi, 20px);
  margin-bottom: 16px;
}
.folder-tile {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 15px;
  box-shadow: var(--elevation);
  min-width: 0;
  padding-right: 8px;
}
.folder-open {
  width: 100%;
  text-align: left;
  min-width: 0;
  padding: 14px 0 14px 15px;
  gap: 12px;
  user-select: none;
}
.folder-open > svg {
  width: 32px;
  height: 32px;
  stroke-width: 1.55;
  color: var(--accent);
  fill: var(--accent-soft);
}
.folder-open > span {
  display: grid;
  min-width: 0;
  gap: 4px;
}
.folder-open b,
.folder-open small {
  display: block;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.folder-open b {
  font-size: 14px;
  color: var(--ink);
}
.folder-open small {
  font-size: 12px;
  color: var(--sub);
}
.edit-dir {
  flex: none;
  padding: 6px;
}
.folder-tile:hover,
.folder-tile.chosen {
  border-color: var(--accent);
}
.folder-tile.chosen,
.library .drop {
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent);
}
.file {
  user-select: none;
}
.file img {
  -webkit-user-drag: none;
}
.rows .file-grid,
.rows .folder-grid {
  grid-template-columns: minmax(0, 1fr);
  gap: 5px;
}
.rows .folder-grid {
  margin-bottom: 5px;
}
.rows .folder-tile,
.rows .file {
  border-radius: 12px;
  box-shadow: none;
}
.rows .folder-open {
  padding: 9px 16px;
  gap: 23px;
}
.rows .folder-open > svg {
  height: 26px;
  margin-left: 6px;
}
.rows .folder-open > span {
  display: flex;
  align-items: center;
  gap: 16px;
}
.rows .folder-open small {
  flex: none;
}
.rows .file {
  display: grid;
  grid-template-columns: 48px minmax(0, 1fr);
  align-items: center;
  gap: 13px;
  padding: 9px 14px;
}
.rows .picture {
  height: 44px;
  background: var(--panel);
  border-radius: 8px;
}
.rows .picture > svg {
  height: 26px;
  width: 26px;
}
.rows .markers,
.rows .mesh-state,
.rows .picture:before {
  display: none;
}
.rows .picture img {
  padding: 1px;
}
.rows .caption {
  display: grid;
  align-items: center;
  column-gap: 12px;
  grid-template-columns:
    minmax(0, 2.3fr) minmax(0, 1.4fr) minmax(0, 1fr)
    minmax(0, 1fr);
  padding: 0;
  row-gap: 2px;
}
.rows .caption b {
  font-size: 14px;
  grid-row: 1;
  grid-column: 1;
}
.rows .caption .info,
.rows .caption .nozzle,
.rows .estimates {
  padding: 0;
  margin: 0;
  font-size: 12px;
  min-width: 0;
}
.rows .caption .info {
  grid-row: 1;
  grid-column: 2;
}
.rows .caption .nozzle {
  grid-row: 2;
  grid-column: 2;
}
.rows .estimates {
  border: none;
  grid-row: 1/3;
  grid-column: 3;
  gap: 3px;
}
.rows .swatches {
  width: 100%;
  margin: 0;
}
.rows .caption > .file-path,
.rows .caption > .origin:not(.moment):not(.backup) {
  margin: 0;
  grid-column: 1;
  grid-row: auto;
  font-size: 11px;
}
.rows .mesh-row {
  grid-row: 1;
  grid-column: 4;
  font-size: 12px;
  color: var(--sub);
}
.rows .moment {
  grid-row: 2;
  grid-column: 4;
}
.aside-note {
  color: var(--sub);
  font-size: 13px;
}
@media (min-width: 970px) {
  .selected-items {
    left: calc(50% + 115px);
    max-width: calc(100% - 310px);
  }
}
@media (max-width: 385px) {
  .title .cache-settings.push {
    width: auto;
  }
}
@container files (max-width:740px) {
  .directory .actions {
    gap: 4px;
    justify-content: space-between;
    flex: 1;
  }
  .directory {
    gap: 5px;
  }
  .directory .actions > button {
    font-size: 12px;
    gap: 4px;
    padding: 8px 4px;
  }
  .aside-note,
  .crumbs {
    width: 100%;
  }
  .rows .caption {
    grid-template-columns: minmax(0, 1fr) 85px;
    gap: 4px;
  }
  .rows .caption .info {
    grid-column: 1;
    grid-row: 2;
    justify-content: flex-start;
    gap: 8px;
  }
  .rows .caption .nozzle {
    grid-column: 1;
    grid-row: 3;
  }
  .rows .mesh-row {
    grid-column: 2;
    grid-row: 1;
  }
  .rows .moment {
    display: none;
  }
  .rows .estimates {
    grid-column: 2;
    grid-row: 2/4;
  }
  .rows .file {
    gap: 9px;
    padding: 8px;
    grid-template-columns: 39px minmax(0, 1fr);
  }
}
@container files (max-width:485px) {
  .folder-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
  }
  .folder-open {
    gap: 7px;
    padding: 11px 0 11px 9px;
  }
  .folder-open b {
    font-size: 13px;
  }
  .folder-open small {
    font-size: 11px;
  }
  .folder-open > svg {
    width: 24px;
    height: 24px;
  }
  .folder-tile {
    padding-right: 3px;
    gap: 0;
  }
  .sort svg {
    display: none;
  }
  .sort select {
    font-size: 12px;
  }
}
@container files (max-width: 365px) {
  .folder-tile:only-child {
    grid-column: 1 / -1;
  }
}
@container files (max-width:310px) {
  .folder-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
