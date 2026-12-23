<script setup lang="ts">
import FileArt from "./FileArt.vue";
import { NativeSelect } from "@/components/ui/native-select";
import {
  Empty,
  EmptyDescription,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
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
  Box,
  FolderOpen,
  RefreshCw,
  Search,
  LoaderCircle,
  Clock3,
  ListOrdered,
} from "@lucide/vue";
import {
  bytes,
  filename,
  filters,
  isStored,
  matches,
  matchesMesh,
  meshLabel,
  printerLabel,
  type SlicedFile,
  plateNumbers,
  findPlate,
  nozzleSummary,
  materialTitle,
  preview,
  stagedPreview,
  type PrintFile,
  type LibrarySession,
  type FileUse,
} from "./fileLibrary";
import type { TaskTarget } from "./taskDetails";
import FileFolders from "./FileFolders.vue";
import { AccessChanged, readViews } from "./viewCache";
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
  session?: LibrarySession;
  picking?: boolean;
  requestedFile?: string;
  initialTrash?: boolean;
  accessPending?: boolean;
  offline: boolean;
  manage: boolean;
  devices: Device[];
  connections: string;
}>();
const emit = defineEmits<{
  pick: [sha: string, label: string];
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
    if (busy.value) linksChanged = true;
    else refresh();
  },
);
const items = shallowRef<PrintFile[]>();
const retained = shallowRef(props.session?.titles);
const waitingForOwner = shallowRef(new Set<string>());
const memory = ref(!!retained.value?.length);
const busy = ref(false),
  error = ref(""),
  query = ref(props.session?.query ?? ""),
  filter = ref(""),
  source = ref(""),
  mesh = ref(""),
  device = ref("");
const selected = ref<string>();
let requested = props.requestedFile;
const pageSize = 24;
const organization = shallowRef<Organization>();
const location = ref(0);
const pane = ref<Pane>(props.initialTrash ? "trash" : "studio");
const sort = ref("recent");
const grid = ref(true);
const feedback = ref("");
const album = ref<InstanceType<typeof StudioPhotos>>();
const trash = computed(() => pane.value === "trash");
watch(
  [query, () => props.session, trash],
  ([value, session, inTrash]) => {
    if (session) session.query = inTrash ? "" : value;
  },
  { flush: "sync" },
);
const titles = computed(() => {
  if (
    !props.manage || !props.session || items.value || !retained.value ||
    trash.value || device.value || mesh.value || source.value || filter.value
  ) return [];
  const text = query.value.trim().toLowerCase();
  return retained.value.filter((title) => title.toLowerCase().includes(text)).slice(0, pageSize);
});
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
  else {
    selected.value = e.key;
    if (!memory.value) visited(e.key);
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
  if (props.session && data?.revision !== organization.value?.revision)
    props.session.titles = undefined;
  organization.value = data;
  if (
    !data ||
    (location.value > 0 &&
      (!byId.value.has(location.value) || hidden(location.value)))
  )
    location.value = 0;
  if (!data && pane.value !== "studio") switchPane("studio");
}
let initialDirectory:
  { organization?: Organization; cache?: CacheStats } | undefined;
watch(
  () => props.manage,
  (allowed) => {
    if (!allowed) updateFolders();
    else if (initialDirectory) {
      updateFolders(initialDirectory.organization);
      cache.value = initialDirectory.cache;
    } else refresh();
    initialDirectory = undefined;
  },
);
const limit = ref(pageSize);
const unavailable = ref(new Set<string>());
const controller = new AbortController();
function discardLibrary() {
  initialDirectory = undefined;
  retained.value = undefined;
  if (props.session) props.session.titles = undefined;
  reset();
  clear();
  requested = selected.value = draft.value = undefined;
  items.value = cache.value = undefined;
  updateFolders();
}
// A deep link can return the manager's list before either the overview or
// access check. Never expose a scoped response until both have matched.
function waitForGrant() {
  return new Promise<void>((resolve) => {
    function done() {
      stop();
      controller.signal.removeEventListener("abort", done);
      window.removeEventListener("pagehide", done);
      resolve();
    }
    const stop = watch(() => props.accessPending, done);
    controller.signal.addEventListener("abort", done);
    window.addEventListener("pagehide", done);
  });
}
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
let linksChanged = false;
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
      {
        onInitialRetry() {
          // The retry reads the current routes. Keep upload invalidations
          // and any route changes that arrive after the new request starts.
          linksChanged = false;
        },
      },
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
      if (!props.picking && (data.libraryScope || props.session)) {
        if (props.accessPending) await waitForGrant();
        if (controller.signal.aborted) return;
        if (!props.manage || !props.session || props.session.scope !== data.libraryScope)
          throw new AccessChanged();
      }
      let listing: PrintFile[] = data.items;
      const waiting = new Set<string>();
      if (
        items.value?.length &&
        view.refreshing &&
        !view.memory &&
        !data.sync?.denied &&
        !data.sync?.snapshots &&
        data.partial
      ) {
        // A cold server may only have local rows. Keep old names visible,
        // without locking the confirmed files behind an unrelated host.
        const arrived = new Set(data.items.map((f: PrintFile) => f.sha256));
        listing = [...listing];
        for (const file of items.value) {
          if (arrived.has(file.sha256)) continue;
          waiting.add(file.sha256);
          listing.push({ ...file, snapshotOnly: true });
        }
      }
      waitingForOwner.value = waiting;
      view.remember?.();
      // The file list can win the initial race with access and telemetry.
      // Apply its directory only once the manager's scope is established.
      initialDirectory = props.accessPending
        ? { organization: data.organization, cache: data.cache }
        : undefined;
      if (props.manage) updateFolders(data.organization);
      // Keep only the local catalogue's titles. No file row, URL, hash,
      // plate or peer metadata survives a change of routes.
      retained.value = undefined;
      if (props.session && !view.memory) {
        const org = organization.value;
        props.session.titles = org && data.organization?.revision === org.revision &&
          !data.sync?.denied && !view.snapshot && !data.error
          ? data.items.flatMap(({ sha256 }: PrintFile) => {
              const title = data.studioTitles?.[sha256];
              return typeof title === "string" && title && !org.trash?.[sha256] &&
                !hidden(org.placements[sha256] ?? 0) ? [title] : [];
            })
          : undefined;
      }
      cache.value = props.manage ? data.cache : undefined;
      memory.value = view.memory || (!!waiting.size && !data.items.length);
      error.value =
        data.error && !listing.length && !view.refreshing
          ? "暂时无法读取文件列表"
          : "";
      items.value = listing;
      if (requested && !view.memory) {
        if (
          !waiting.has(requested) &&
          listing.some((f) => f.sha256 === requested)
        ) {
          selected.value = requested;
          requested = undefined;
        } else if (!view.refreshing)
          error.value = "分享的文件暂不可用，请检查回收站或稍后重试";
      }
      if (selected.value && !detail.value) selected.value = undefined;
    }
  } catch (cause) {
    if (controller.signal.aborted) return;
    initialDirectory = undefined;
    if (cause instanceof AccessChanged) discardLibrary();
    memory.value = true;
    clear();
    error.value =
      cause instanceof AccessChanged
        ? "无法访问文件，请检查权限后重试"
        : items.value?.length
          ? ""
          : "暂时无法读取文件列表";
  } finally {
    busy.value = false;
    if (reloadPending || linksChanged) {
      reloadPending = false;
      linksChanged = false;
      void load();
    } else scheduleCheck();
  }
}
function refresh() {
  if (!document.hidden) load();
}
function restorePage(event: PageTransitionEvent) {
  if (event.persisted) refresh();
}
onMounted(() => {
  load();
  timer = window.setInterval(refresh, 30000);
  document.addEventListener("visibilitychange", refresh);
  window.addEventListener("online", refresh);
  window.addEventListener("pagehide", discardLibrary);
  window.addEventListener("pageshow", restorePage);
});
onBeforeUnmount(() => {
  clearInterval(timer);
  clearTimeout(progressTimer);
  document.removeEventListener("visibilitychange", refresh);
  window.removeEventListener("online", refresh);
  window.removeEventListener("pagehide", discardLibrary);
  window.removeEventListener("pageshow", restorePage);
  controller.abort();
});
const devices = computed(() => {
  // Only the collector can confirm that multiple IDs refer to one physical
  // printer. Keep all IDs for filtering and keep the original use for actions.
  const groups = new Map<string, string[]>();
  for (const d of props.devices) {
    const key = d.entityId ?? d.studioPhysical ??
      d.connections?.map(c => c.id).sort()[0] ?? d.alternateOf ?? d.id;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(d.id);
    if (d.studioPhysical) groups.get(key)!.push("studio_" + d.studioPhysical.slice(0, 32));
  }
  const owners = new Map(props.devices.map((d) => [d.id, d]));
  const ids = new Map<string, string>();
  for (const [key, group] of groups) {
    for (const id of group) ids.set(id, key);
  }
  const options = new Map<string, { name: string; ids: Set<string> }>();
  for (const f of items.value ?? []) {
    for (const use of f.uses) {
      const key = ids.get(use.device) ?? use.device;
      const group = groups.get(key) ?? [use.device];
      if (options.has(key)) continue;
      const device = owners.get(use.device) ?? group.map(id => owners.get(id)).find(d => d && !d.alternateOf);
      const owner = device?.alternateOf
        ? owners.get(device.alternateOf)
        : device;
      options.set(key, {
        name: owner?.name ?? printerLabel(use),
        ids: new Set(group),
      });
    }
  }
  return options;
});
const deviceFilter = computed(
  () => devices.value.get(device.value)?.ids ?? device.value,
);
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
      deviceFilter.value,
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
  () =>
    !props.picking &&
    props.manage &&
    !!organization.value &&
    !memory.value &&
    !props.offline,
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
    <CacheSettings
      v-if="manage && !picking"
      class="push"
      :stats="cache"
      @changed="retry"
    />
    <template v-if="manage && !trash && !picking">
      <input hidden ref="picker" type="file" multiple @change="importFiles" />
      <Button
        type="button"
        class="import-files"
        aria-label="上传文件"
        title="上传任意类型文件到当前目录，每个文件最大 24 MiB"
        :disabled="!!uploading || offline || memory"
        @click="picker?.click()"
      >
        <Upload /><span>上传文件</span>
      </Button>
    </template>
    <Button
      variant="ghost"
      size="icon"
      class="icon"
      :class="{ push: !manage }"
      type="button"
      :disabled="busy"
      aria-label="刷新文件"
      @click="retry"
    >
      <RefreshCw :class="{ spin: busy }" />
    </Button>
  </div>
  <div class="library" :class="{ rows: !grid, trash }">
    <FileTabs
      v-if="manage && !picking"
      :pane="pane"
      @select="(id) => (id === 'dataset' ? emit('dataset') : switchPane(id))"
    />
    <div
      v-if="uploading || results.length"
      class="import-status px-3.5 py-3 mb-3.5 bg-accent text-foreground rounded-lg wrap-anywhere overflow-auto"
      role="status"
    >
      <Button
        variant="ghost"
        size="icon"
        v-if="!uploading"
        aria-label="关闭上传结果"
        @click="results = []"
      >
        <X />
      </Button>
      <div v-if="uploading">{{ uploading }}</div>
      <div v-for="(result, index) in results" :key="index">{{ result }}</div>
    </div>
    <div class="file-browser">
      <div class="toolbar">
        <div
          class="filters segments bg-border/60"
          role="group"
          aria-label="筛选文件"
        >
          <Button
            variant="segment"
            size="default"
            v-for="[key, name] in filters"
            :key="key"
            :aria-pressed="filter === key"
            @click="filter = key"
          >
            {{ name }}
          </Button>
        </div>
        <div class="pickers gap-2.5 min-w-0">
          <label class="picker source-filter">
            <NativeSelect v-model="source" aria-label="上传来源">
              <option value="">上传来源</option>
              <option value="web">网页上传</option>
              <option value="mcp">MCP 上传</option></NativeSelect
            ><ChevronDown aria-hidden="true" />
          </label>
          <label class="picker mesh-filter">
            <NativeSelect v-model="mesh" aria-label="筛选网格">
              <option value="">网格状态</option>
              <option value="yes">有网格</option>
              <option value="no">无网格</option>
              <option value="unknown">尚未确认</option></NativeSelect
            ><ChevronDown aria-hidden="true" />
          </label>
          <label class="picker"
            ><NativeSelect v-model="device" aria-label="筛选设备">
              <option value="">全部设备</option>
              <option v-for="[id, option] in devices" :value="id" :key="id">
                {{ option.name }}
              </option></NativeSelect
            ><ChevronDown aria-hidden="true"
          /></label>
          <label class="search"
            ><Search aria-hidden="true" /><Input
              embedded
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
      <div
        class="notice text-muted-foreground rounded-xl bg-card border border-border mb-4 gap-3"
        v-if="error"
        role="alert"
      >
        {{ error
        }}<Button
          variant="link"
          size="inline"
          type="button"
          :disabled="busy"
          @click="retry"
          >重试</Button
        >
      </div>
      <div
        v-if="trash && organization?.deferred"
        class="notice text-muted-foreground rounded-xl bg-card border border-border mb-4 gap-3"
        role="status"
      >
        {{ organization.deferred }} 个到期的 3MF 文件仍有任务使用，已暂缓清理。
      </div>
      <div
        v-if="feedback"
        class="notice text-muted-foreground rounded-xl bg-card border border-border mb-4 gap-3"
        role="alert"
      >
        {{ feedback }}
        <Button variant="link" size="inline" @click="feedback = ''"
          >关闭</Button
        >
      </div>
      <template v-if="manage && organization">
        <FileFolders
          v-if="!picking"
          ref="editor"
          :data="organization"
          :location="location"
          :offline="offline || memory"
          @done="clear"
          @changed="updateFolders"
          @error="feedback = $event"
          @refresh="retry"
        />
        <div class="directory justify-between flex-wrap gap-3 text-xs">
          <nav
            class="crumbs min-w-0 max-w-full flex-wrap text-muted-foreground"
            aria-label="文件夹路径"
            v-if="pane === 'studio'"
          >
            <Button
              variant="ghost"
              size="icon"
              title="返回"
              aria-label="返回上一个文件夹"
              :disabled="!backStack.length"
              @click="navigate(true)"
            >
              <ArrowLeft />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              title="前进"
              aria-label="前进"
              :disabled="!forwardStack.length"
              @click="navigate(false)"
            >
              <ArrowRight />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              v-if="location"
              aria-label="上一级"
              @click="enter(trail.at(-1)?.parent || 0)"
            >
              <ArrowUp />
            </Button>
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
          <div v-else class="aside-note text-muted-foreground text-xs">
            模型与切片保留 30 天，使用中的项目暂不清理
          </div>
          <div class="actions gap-1.5 flex-wrap">
            <Button
              variant="link"
              size="inline"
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
            </Button>
            <Button
              variant="link"
              size="inline"
              v-if="!picking && pane === 'studio'"
              class="new-folder"
              :disabled="memory || offline"
              @click="command('create')"
            >
              <FolderPlus />新建文件夹
            </Button>
            <Button
              variant="link"
              size="inline"
              v-if="!picking"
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
            </Button>
            <label class="sort"
              ><ArrowDownAZ /><NativeSelect
                v-model="sort"
                aria-label="排序方式"
              >
                <option value="recent">最新优先</option>
                <option value="oldest">最早优先</option>
                <option value="name">名称</option>
                <option value="size">大小</option>
              </NativeSelect></label
            >
            <div class="modes gap-px rounded-md">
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
          <div
            class="selected-items actions gap-1.5 flex-wrap border border-input bg-card text-xs px-2.5 py-2"
            v-if="multi || chosen.length"
          >
            <b>已选 {{ chosen.length }} 项</b>
            <Button
              variant="link"
              size="inline"
              @click="selectAll"
              :disabled="!entries.length"
            >
              {{ entries.length > 512 ? "选择前 512 项" : "全选" }}
            </Button>
            <template v-if="!trash">
              <Button
                variant="link"
                size="inline"
                v-if="single"
                @click="openChosen"
              >
                <SquareArrowOutUpRight />打开
              </Button>
              <Button
                variant="link"
                size="inline"
                v-if="chosen.length"
                :disabled="offline"
                @click="command(unpin ? 'unpin' : 'pin')"
              >
                <PinOff v-if="unpin" /><Pin v-else />{{
                  unpin ? "取消置顶" : "置顶"
                }}
              </Button>
              <Button
                variant="link"
                size="inline"
                v-if="single"
                @click="command(single.folder ? 'edit' : 'rename')"
              >
                <Pencil />重命名
              </Button>
              <Button
                variant="link"
                size="inline"
                :disabled="!chosen.length"
                @click="command('move')"
              >
                <FolderInput />移动到
              </Button>
              <Button
                variant="link"
                size="inline"
                v-if="onlyFiles"
                :disabled="downloading"
                @click="bundle"
              >
                <Download />打包下载
              </Button>
              <Button
                variant="link"
                size="inline"
                class="warn"
                :disabled="!chosen.length"
                @click="command('trash')"
              >
                <Trash2 />移入回收站
              </Button>
            </template>
            <Button
              variant="link"
              size="inline"
              v-else
              :disabled="!chosen.length"
              @click="command('restore')"
            >
              <ArchiveRestore />恢复
            </Button>
            <Button
              variant="link"
              size="inline"
              v-if="trash"
              class="warn"
              :disabled="!chosen.length"
              @click="command('purge')"
            >
              <Trash2 />永久删除
            </Button>
            <Button
              variant="link"
              size="inline"
              class="push"
              aria-label="取消选择"
              @click="clear"
            >
              <X />
            </Button>
          </div>
          <div
            v-if="menu"
            class="file-menu border border-input bg-card text-xs overflow-y-auto p-1.5"
            role="menu"
            :style="{ left: menu.x + 'px', top: menu.y + 'px' }"
          >
            <template v-if="!trash">
              <Button
                variant="link"
                size="inline"
                v-if="single"
                role="menuitem"
                @click="openChosen"
              >
                <FolderOpen />打开
              </Button>
              <Button
                variant="link"
                size="inline"
                role="menuitem"
                v-if="chosen.length"
                :disabled="offline"
                @click="command(unpin ? 'unpin' : 'pin')"
              >
                <PinOff v-if="unpin" /><Pin v-else />{{
                  unpin ? "取消置顶" : "置顶"
                }}
              </Button>
              <Button
                variant="link"
                size="inline"
                v-if="single"
                role="menuitem"
                @click="command(single.folder ? 'edit' : 'rename')"
              >
                <Pencil />重命名
              </Button>
              <Button
                variant="link"
                size="inline"
                role="menuitem"
                @click="command('move')"
              >
                <FolderInput />移动到
              </Button>
              <Button
                variant="link"
                size="inline"
                v-if="onlyFiles"
                role="menuitem"
                :disabled="downloading"
                @click="bundle"
              >
                <Download />打包下载
              </Button>
              <Button
                variant="link"
                size="inline"
                class="warn"
                role="menuitem"
                @click="command('trash')"
              >
                <Trash2 />移入回收站
              </Button>
            </template>
            <template v-else>
              <Button
                variant="link"
                size="inline"
                role="menuitem"
                @click="command('restore')"
              >
                <ArchiveRestore />恢复
              </Button>
              <Button
                variant="link"
                size="inline"
                class="warn"
                role="menuitem"
                @click="command('purge')"
              >
                <Trash2 />永久删除
              </Button>
            </template>
          </div>
        </Teleport>
      </template>
      <div v-if="titles.length" class="file-grid grid" role="list" aria-label="工作室文件">
        <div v-for="(title, index) in titles" :key="index" role="listitem">
          <button class="file" disabled draggable="false" :title="title">
            <span class="picture w-full relative grid place-items-center text-ring">
              <Box aria-hidden="true" />
            </span>
            <span class="caption w-full flex flex-col">
              <b>{{ title.replace(/(?:\.gcode)?\.3mf$/i, "") || title }}</b>
            </span>
          </button>
        </div>
      </div>
      <Empty
        v-else-if="busy && !items?.length && !children.length"
        role="status"
        class="surface min-h-48 gap-2 text-muted-foreground"
      >
        <LoaderCircle class="spin" aria-hidden="true" />正在读取文件…
      </Empty>
      <Empty
        v-else-if="items && !filtered.length && !children.length"
        role="status"
        class="empty surface gap-2 p-5"
        :class="trash ? 'min-h-32' : 'min-h-48'"
      >
        <EmptyMedia
          variant="icon"
          class="mb-1 bg-accent text-accent-foreground"
        >
          <FolderOpen aria-hidden="true" />
        </EmptyMedia>
        <EmptyTitle v-if="mesh && detecting">正在检测模型网格…</EmptyTitle>
        <template v-else-if="filter || device || query || mesh || source">
          <EmptyTitle>没有符合条件的文件</EmptyTitle>
          <Button variant="link" size="inline" @click="reset">清除筛选</Button>
        </template>
        <EmptyTitle v-else-if="trash">回收站中没有模型或切片</EmptyTitle>
        <template v-else-if="location > 0">
          <EmptyTitle>此文件夹中还没有文件</EmptyTitle>
          <Button variant="link" size="inline" @click="enter(0)"
            >返回工作室文件</Button
          >
        </template>
        <template v-else>
          <EmptyTitle>暂无文件</EmptyTitle>
          <EmptyDescription
            >保存的模型、归档文件和排队中的切片会显示在这里</EmptyDescription
          >
        </template>
      </Empty>
      <div
        v-for="group in shown"
        :key="String(group.pinned)"
        :class="{
          'pin-group': group.pinned,
          mixed: group.files.length && group.dirs.length,
        }"
      >
        <div
          class="folder-grid grid mb-4"
          v-if="group.dirs.length"
          aria-label="子文件夹"
        >
          <div
            class="folder-tile bg-card border border-border shadow-panel min-w-0 pr-2"
            v-for="item in group.dirs"
            :key="item.key"
            :class="{
              chosen: selection?.includes(item.key),
              drop: dragTarget === item.folder.id,
            }"
            @dragover="over(item.folder.id, $event)"
            @dragleave="dragTarget = undefined"
            @drop="drop(item.folder.id, $event)"
            @contextmenu="!picking && context(item.key, $event)"
          >
            <button
              class="folder-open"
              :draggable="!picking && !memory && !offline && !trash"
              @dragstart="startDrag(item.key, $event)"
              @dragend="endDrag"
              :aria-pressed="!!selection?.includes(item.key)"
              @click="
                picking ? enter(item.folder.id) : clicked(item.key, $event)
              "
              @dblclick="!picking && dbl(item.key)"
            >
              <Folder /><span
                ><b
                  ><Pin
                    v-if="group.pinned"
                    class="pin-icon inline-block w-3.5 h-3.5 text-accent-foreground"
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
            <Button
              variant="ghost"
              size="icon"
              class="edit-dir"
              v-if="!trash && !picking"
              :aria-label="'编辑文件夹 ' + item.name"
              @click="command('edit', [item])"
            >
              <Ellipsis />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              class="edit-dir"
              v-else
              :aria-label="'恢复 ' + item.name"
              @click="command('restore', [item])"
            >
              <ArchiveRestore />
            </Button>
          </div>
        </div>
        <div
          v-if="group.files.length"
          class="file-grid grid"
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
              :class="{ choice: picking }"
              :title="alias || filename(use)"
              :draggable="
                !picking &&
                manage &&
                !!organization &&
                !trash &&
                !memory &&
                !offline &&
                !file.snapshotOnly
              "
              @dragstart="startDrag(file.sha256, $event)"
              @dragend="endDrag"
              @contextmenu="
                !picking && !file.snapshotOnly && context(file.sha256, $event)
              "
              :aria-haspopup="selection ? undefined : 'dialog'"
              :aria-pressed="selection?.includes(file.sha256)"
              :disabled="
                accessPending ||
                ((memory || file.snapshotOnly) &&
                  (picking || trash || !!selection)) ||
                (!!selection &&
                  selection.length >= 512 &&
                  !selection.includes(file.sha256))
              "
              @click="
                picking
                  ? emit('pick', file.sha256, alias || filename(use))
                  : memory || file.snapshotOnly
                    ? openItem({ key: file.sha256, name: filename(use) })
                    : clicked(file.sha256, $event)
              "
              @dblclick="!picking && dbl(file.sha256)"
            >
              <span
                class="picture w-full relative grid place-items-center text-ring"
              >
                <FileArt
                  :file="file"
                  :use="use"
                  :base="base"
                  :plate="plate"
                  :memory="memory || waitingForOwner.has(file.sha256)"
                  :unavailable="unavailable"
                />
                <span
                  v-if="!file.attachment"
                  class="mesh-state items-center gap-1 absolute right-2 text-muted-foreground border border-hairline"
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
                  class="markers absolute justify-between gap-1"
                  v-if="selection && (multi || selection.includes(file.sha256))"
                >
                  <span class="check" aria-hidden="true"
                    ><Check v-if="selection.includes(file.sha256)"
                  /></span>
                </span>
                <span v-else class="markers absolute justify-between gap-1">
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
              <span class="caption w-full flex flex-col">
                <b
                  ><Pin
                    v-if="group.pinned"
                    class="pin-icon inline-block w-3.5 h-3.5 text-accent-foreground"
                    aria-label="已置顶"
                  />{{ alias || displayName(use) }}</b
                >
                <span v-if="!grid && !file.attachment" class="mesh-row">{{
                  meshLabel(file, plate)
                }}</span>
                <span
                  v-if="!grid"
                  class="origin moment block text-muted-foreground text-2xs truncate"
                  >{{
                    stamp && stamp > 1
                      ? new Date(stamp * 1000).toLocaleString("zh-CN", {
                          month: "2-digit",
                          day: "2-digit",
                          hour: "2-digit",
                          minute: "2-digit",
                        })
                      : "—"
                  }}</span
                >
                <span
                  v-if="path && all"
                  class="file-path block text-muted-foreground mt-1 text-2xs truncate"
                  :title="path"
                  ><Folder aria-hidden="true" />{{ path }}</span
                >
                <span
                  class="info gap-1.5 mt-1 text-2xs justify-between text-muted-foreground"
                >
                  <span
                    :title="
                      slice?.model
                        ? '切片机型 · ' + slice.model
                        : printerLabel(use)
                    "
                    >{{ slice?.model || printerLabel(use) }}</span
                  >
                  <span>{{ bytes(file.size) }}</span>
                </span>
                <span
                  v-if="spec"
                  class="nozzle text-muted-foreground tabular-nums block wrap-anywhere"
                  :title="'切片喷嘴 · ' + spec"
                  >{{ spec }}</span
                >
                <span
                  v-if="
                    slice &&
                    (slice.seconds || slice.grams != null || colors.length)
                  "
                  class="estimates text-muted-foreground tabular-nums flex items-center"
                  :title="'第 ' + plate + ' 盘 · 切片预估'"
                >
                  <span
                    v-if="slice.seconds"
                    class="time flex items-center gap-1"
                    ><Clock3 aria-hidden="true" />{{
                      compactTime(slice.seconds)
                    }}</span
                  >
                  <span v-if="slice.grams != null">{{ slice.grams }} g</span>
                  <span
                    v-if="colors.length"
                    class="swatches flex items-center ml-auto"
                    role="list"
                    aria-label="切片耗材"
                  >
                    <span
                      v-for="(f, i) of colors.slice(0, 4)"
                      :key="i"
                      role="listitem"
                      class="swatch w-3.5 h-3.5 rounded-full"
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
      <Button
        variant="link"
        size="inline"
        v-if="filtered.length > limit"
        class="more"
        @click="limit += pageSize"
      >
        加载更多文件 <ChevronDown />
      </Button>
      <StudioPhotos
        v-if="manage && trash"
        key="trash"
        ref="album"
        mode="trash"
        :offline="offline"
        :connections="connections"
      />
      <FileDialog
        v-if="detail"
        :alias="organization?.names?.[detail.sha256]"
        @downloaded="downloaded([detail!.sha256])"
        :key="detail.sha256"
        :file="detail"
        :devices="props.devices"
        :offline="
          offline || memory || (!!detail.snapshotOnly && !detail.cachedOriginal)
        "
        :directory-only="memory || waitingForOwner.has(detail.sha256)"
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
          matches(detail, filter, deviceFilter, query, mesh, source) ||
          matches(detail, filter, deviceFilter, '', mesh, source) ||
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
  background: var(--accent-foreground);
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
  max-height: 150px;
  font-size: 13px;
  line-height: 1.65;
}
.import-status button {
  float: right;
  color: var(--muted-foreground);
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
.library {
  container: files / inline-size;
}
.toolbar,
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
label {
  min-width: 0;
  border: 1px solid var(--input);
  border-radius: 10px;
  background: var(--card);
  color: var(--muted-foreground);
}
label:focus-within {
  border-color: var(--accent-foreground);
  box-shadow: 0 0 0 3px
    color-mix(in srgb, var(--accent-foreground) 16%, transparent);
}
label svg,
.more svg {
  flex: none;
  width: 17px;
  height: 17px;
}
input,
select {
  box-shadow: none;
  background: transparent;
  font-size: 14px;
  color: var(--foreground);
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
  bottom: 7px;
  font-size: 11px;
  font-weight: 550;
  padding: 3px 6px;
  border-radius: 7px;
  background: color-mix(in srgb, var(--card) 92%, transparent);
}
.mesh-state.positive {
  color: var(--accent-foreground);
  background: color-mix(in srgb, var(--accent) 94%, var(--card));
  border-color: color-mix(in srgb, var(--accent-foreground) 14%, transparent);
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
  grid-template-columns: repeat(auto-fill, minmax(208px, 1fr));
  gap: clamp(12px, 1.6cqi, 20px);
}
.file {
  width: 100%;
  text-align: left;
  overflow: hidden;
  background: var(--card);
  border: 1px solid var(--border);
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
.caption {
  flex: 1;
}
.nozzle,
.estimates {
  font-size: 12px;
  line-height: 1.5;
}
.nozzle {
  margin-top: 3px;
}
.estimates {
  border-top: 1px solid var(--hairline);
  padding-top: 8px;
  margin-top: auto;
  white-space: nowrap;
  flex-wrap: wrap;
  gap: 5px 12px;
}
.time svg {
  width: 14px;
  height: 14px;
}
.swatches {
  gap: 3px;
}
.swatch {
  box-shadow: inset 0 0 0 1px
    color-mix(in srgb, var(--foreground) 17%, transparent);
  outline: 1px solid var(--card);
}
.swatch.unknown {
  background: repeating-linear-gradient(
    135deg,
    var(--muted) 0 3px,
    var(--border) 3px 5px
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
  border-color: var(--ring);
  box-shadow: var(--hover-elevation);
}
.file[aria-pressed="true"] {
  border-color: var(--accent-foreground);
  box-shadow: 0 0 0 2px var(--accent-foreground);
}
.file:disabled {
  opacity: 0.6;
}
.markers .check {
  margin-left: auto;
  width: 23px;
  height: 23px;
  border: 1px solid var(--input);
  border-radius: 50%;
  padding: 3px;
  background: var(--card);
}
[aria-pressed="true"] .markers .check {
  color: var(--primary-foreground);
  border-color: var(--primary);
  background: var(--primary);
}
.markers .check svg {
  width: 16px;
  height: 16px;
  stroke-width: 3px;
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
  isolation: isolate;
  background: linear-gradient(180deg, var(--muted), var(--card));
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
  inset: 9px 9px auto;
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
  background: var(--warning-soft);
  color: var(--warning);
}
.markers .mcp {
  margin-left: auto;
  background: var(--accent);
  color: var(--accent-foreground);
}
.markers svg {
  width: 13px;
  height: 13px;
}
.caption {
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
.info span:last-child {
  flex-shrink: 0;
}
.notice {
  padding: 15px;
}
.more,
.notice button {
  color: var(--accent-foreground);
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
  margin-bottom: 15px;
}
.crumbs {
  gap: 3px;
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
  color: var(--foreground);
  font-weight: 550;
}
.crumbs button:not(:last-child) {
  color: var(--muted-foreground);
}
.crumbs button:disabled {
  opacity: 0.36;
}
.crumbs button:enabled:hover,
.actions button:enabled:hover,
.actions button[aria-pressed="true"],
.edit-dir:hover,
.file-menu button:hover {
  background: var(--accent);
  color: var(--accent-foreground);
}
.actions button,
.edit-dir,
.file-menu button {
  font-size: 13px;
  padding: 8px 10px;
  font-weight: 550;
  color: var(--muted-foreground);
  border-radius: 9px;
  white-space: nowrap;
}
.actions .new-folder {
  color: var(--accent-foreground);
}
.actions .warn,
.file-menu .warn {
  color: var(--destructive);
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
  background: color-mix(in srgb, var(--border) 62%, var(--background));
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
  box-shadow:
    0 9px 34px #0e224424,
    0 2px 5px #0e224410;
  border-radius: 16px;
}
.selected-items {
  bottom: max(18px, env(safe-area-inset-bottom));
  width: max-content;
  max-width: calc(100% - 28px);
  left: 50%;
  transform: translateX(-50%);
}
.selected-items b {
  color: var(--accent-foreground);
  padding: 0 10px;
}
.pin-icon {
  fill: var(--accent);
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
  width: 181px;
}
.file-menu button {
  width: 100%;
  font-size: 14px;
  padding: 10px;
}
.folder-grid {
  grid-template-columns: repeat(auto-fill, minmax(208px, 1fr));
  gap: clamp(12px, 1.6cqi, 20px);
}
.folder-tile {
  border-radius: 15px;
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
  color: var(--accent-foreground);
  fill: var(--accent);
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
  color: var(--foreground);
}
.folder-open small {
  font-size: 12px;
  color: var(--muted-foreground);
}
.edit-dir {
  flex: none;
  padding: 6px;
}
.folder-tile:hover,
.folder-tile.chosen {
  border-color: var(--accent-foreground);
}
.folder-tile.chosen,
.library .drop {
  background: var(--accent);
  box-shadow: inset 0 0 0 1px var(--accent-foreground);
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
  background: var(--muted);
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
.rows .mesh-row {
  grid-row: 1;
  grid-column: 4;
  font-size: 12px;
  color: var(--muted-foreground);
}
.rows .moment {
  grid-row: 2;
  grid-column: 4;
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
