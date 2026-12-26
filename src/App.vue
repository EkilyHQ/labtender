<script setup lang="ts">
import { interruptedAction } from "./operationNotice";
import ChatBoard from "./ChatBoard.vue";
import { useChat } from "./chat";
import { MessageCircle } from "@lucide/vue";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { staleDevice, freshness } from "./devices";
import { clearHealth, lostFeed, observeLinks, updatedAt, useDelayed } from "./studioHealth";
import SoftwareUpdate from "./SoftwareUpdate.vue";
import { computed, ref, shallowRef, watch, watchEffect } from "vue";
import {
  Menu,
  X,
  SlidersHorizontal,
  ChevronRight,
  Activity,
  LoaderCircle,
  LayoutGrid,
  FolderOpen,
  ListChecks,
  Image as PhotoIcon,
} from "@lucide/vue";
import { Spool } from "@lucide/vue";
import MetricList from "./MetricList.vue";
import { formatReading, kindIcon, retiredDevice } from "./templates";
import PendingPhotos from "./PendingPhotos.vue";
import FoldGroup from "./FoldGroup.vue";
import Materials from "./Materials.vue";
import FileTabs from "./FileTabs.vue";
import Files from "./Files.vue";
import StudioPhotos from "./StudioPhotos.vue";
import { dark } from "./theme";
import DeviceCard from "./DeviceCard.vue";
import StudioReport from "./StudioReport.vue";
import StudioTasks from "./StudioTasks.vue";
import TaskGantt from "./TaskGantt.vue";
import TaskViewer from "./TaskViewer.vue";
import type { TaskTarget } from "./taskDetails";
import DeviceBadge from "./DeviceBadge.vue";
import NewJobButton from "./NewJobButton.vue";
import PhotoTasks from "./PhotoTasks.vue";
import PrinterDetail from "./PrinterDetail.vue";
import {
  type Device,
  type PrintQueue,
  status,
  deviceTone,
  media,
  ribbon,
  active,
  issue,
  neutral,
  time,
} from "./devices";
import { LayoutDashboard, ArrowLeft } from "@lucide/vue";
import "./style.css";
import "./sidebar.css";
import { observeAlerts, resetAlerts } from "./browserAlerts";
import { studioReady } from "./studioRequest";
import { registerStudioDevices, type SharedNode } from "./mesh";
import { clearViews, setViewScope } from "./viewCache";
import { watchDashboard } from "./dashboardStream";
type Snapshot = {
  studioTasks?: boolean;
  libraryScope?: string;
  sharedNodes?: SharedNode[];
  snapshotNodes?: SharedNode[];
  viewScope?: string;
  viewPending?: string[];
  brandingRevision: string;
  system: {
    cpu: number;
    temperature: number | null;
    ram: number;
    memoryMB: number;
    disk: number;
    diskGB: number;
    uptime: number;
  };
  devices: Device[];
  demo: boolean;
  timestamp: number;
};
const data = ref<Snapshot>();
// A cut to the browser's own event stream must not clear the dashboard
// or leave an old queue, camera or an active control in the component tree.
const failure = ref(false);
const denied = ref(false);
const unavailable = useDelayed(() => failure.value && !data.value, 3500);
const displayDevices = computed(() => {
  // The owner's ID still scopes every operation. Qualify only names which
  // actually denote multiple distinct physical devices.
  const all = data.value?.devices ?? [];
  const names = new Map<string, number>();
  for (const d of all) {
    if (d.alternateOf) continue;
    const label = d.nativeName ?? d.name;
    names.set(label, (names.get(label) ?? 0) + 1);
  }
  const devices = all.map(d => d.nativeName && names.get(d.nativeName) === 1
    ? { ...d, name: d.nativeName } : d);
  if (!failure.value) return devices;
  return devices.map((d): Device => ({
    id: d.id,
    name: d.name,
    model: d.model,
    openFrame: d.openFrame,
    kind: d.kind,
    alternateOf: d.alternateOf,
    entityId: d.entityId,
    printQueue: d.printQueue ? { ...d.printQueue, readOnly: true } : undefined,
    studioHistory: d.studioHistory,
    studioPhysical: d.studioPhysical,
    studioPlan: d.studioPlan,
    meshHost: d.meshHost,
    meshNode: d.meshNode,
    meshOnline: d.meshNode ? false : undefined,
    meshQuality: d.meshQuality,
    nativeName: d.nativeName,
    categoryId: d.categoryId,
    categoryLabel: d.categoryLabel,
    templateId: d.templateId,
    templateName: d.templateName,
    state: "OFFLINE",
    online: false,
    connection: "stale",
    canReprint: false,
    studioPending: d.studioPending,
    lastState: d.lastState ?? d.state,
    progress: d.progress,
    updated: d.updated,
    task: null,
    layer: null,
    layers: null,
    minutes: null,
    errors: [],
    panels: d.panels?.includes("camera") ? ["camera"] : [],
    cameraStream: d.cameraStream,
    materials: [],
    temperatures: {},
  }));
});
const distinct = computed(() =>
  displayDevices.value.filter((d) => !d.alternateOf),
);
const shared = computed(() => data.value?.sharedNodes ?? []);
const readable = computed(() => [
  ...shared.value,
  ...(data.value?.snapshotNodes ?? []).map((n) => ({ ...n, offline: true })),
]);
const catalogKey = computed(() =>
  shared.value
    .map((n) => (n.via ? n.nodeId + "@" + n.via : n.nodeId))
    .sort()
    .join(","),
);
const selected = ref("");
// Follow the physical device, but never retarget an open editor or preflight.
let followDevice = "";
const task = ref<TaskTarget>();
const taskDevice = computed(() => {
  const t = task.value;
  if (t?.kind === "queue" && t.taskId && t.physical)
    return distinct.value.find(d => d.studioPhysical === t.physical &&
      d.printQueue?.items.some(item => (d.studioPlan || item.studioAsset)
        && item.taskId === t.taskId && item.id === t.entry));
  return displayDevices.value.find((d) => d.id === t?.device);
});
watch(selected, () => {
  task.value = undefined;
});
const brand = ref({
  name: "Labtender",
  logo: null as string | null,
  revision: "",
});
let loadingBrand = false;
window.addEventListener("brand-saved", (e) => {
  brand.value = (e as CustomEvent).detail;
});
async function syncBrand(revision: string) {
  if (loadingBrand || brand.value.revision === revision) return;
  loadingBrand = true;
  const old = brand.value.revision;
  try {
    const r = await fetch("/api/v1/branding");
    if (!r.ok) return;
    const b = await r.json();
    if (brand.value.revision === old) {
      brand.value = b;
      window.dispatchEvent(new CustomEvent("brand-sync", { detail: b }));
    }
  } catch {
    /* Retry with the next snapshot. */
  } finally {
    loadingBrand = false;
  }
}
function updateQueue(id: string, queue: PrintQueue) {
  const device = data.value?.devices.find((d) => d.id === id);
  if (!device || device.printQueue?.readOnly || device.printQueue?.planId !== queue.planId) return;
  const changed = new Set<string>();
  for (const row of data.value?.devices ?? []) {
    if (row.id !== id && (!queue.planId || row.printQueue?.planId !== queue.planId)) continue;
    if (queue.revision <= (row.printQueue?.revision ?? -1)) continue;
    row.printQueue = { ...queue, generation: row.printQueue?.generation };
    changed.add(row.id);
  }
  for (const row of data.value?.devices ?? [])
    for (const route of row.connections ?? [])
      if (changed.has(route.id)) route.waiting = queue.items.length;
}
function update(v: Snapshot, clockReset = false) {
  if (clockReset || !data.value || v.timestamp >= data.value.timestamp) {
    // Filtering the decoder's baseline would shift the indices of later deltas.
    v = { ...v, devices: v.devices.filter((d) => !retiredDevice(d)) };
    // A snapshot taken before a management reply can arrive afterwards.
    const previous =
      v.viewScope === data.value?.viewScope ? data.value : undefined;
    for (const device of v.devices) {
      const prior = previous?.devices.find((d) =>
        device.printQueue?.planId
          ? d.printQueue?.planId === device.printQueue.planId
          : d.id === device.id && d.entityId === device.entityId)?.printQueue;
      if (
        prior &&
        device.printQueue &&
        !prior.readOnly &&
        !device.printQueue.readOnly &&
        prior.generation === device.printQueue.generation &&
        prior.planId === device.printQueue.planId &&
        prior.revision > device.printQueue.revision
      )
        device.printQueue = prior;
    }
    studioReady.value = !!v.studioTasks;
    registerStudioDevices(v.studioTasks ? v.devices : []);
    if (!previous) resetAlerts();
    observeAlerts(v.devices);
    data.value = v;
    syncBrand(v.brandingRevision);
    failure.value = false;
    denied.value = false;
    if (manage.value) observeLinks(readable.value);
    if (retryAccess !== undefined && performance.now() >= retryAccess) void permissions();
  }
}
watch(failure, (offline) => {
  if (offline && (task.value?.kind !== "record" || task.value.live)) task.value = undefined;
});
function eta(p: Device) {
  if (p.minutes == null || p.state !== "RUNNING" || !data.value) return "";
  const base = new Date(data.value.timestamp * 1000);
  const end = new Date(base.getTime() + p.minutes * 60000);
  return (
    (end.toDateString() === base.toDateString()
      ? ""
      : end.toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" }) +
        " ") + time(end.getTime() / 1000).slice(0, 5)
  );
}
const manage = ref<boolean | null>(null);
watch(
  () =>
    manage.value === null || !data.value
      ? ""
      : [
          manage.value,
          data.value.viewScope,
          data.value.libraryScope,
          readable.value
            .map((n) => n.nodeId)
            .sort()
            .join(","),
        ].join("|"),
  setViewScope,
  { immediate: true, flush: "sync" },
);
// Keep the same components across a transient link loss. Reset displayed
// projections as well as memory on revocation or an identity change.
const accessEpoch = ref(0);
const requestedFile = ref<string>();
watch(
  [() => data.value?.viewScope, manage, () => data.value?.libraryScope],
  ([next, allowed, studio], [old, prior, previous]) => {
    if (
      (old && old !== next) ||
      (prior !== null && prior !== allowed) ||
      ((old || previous) && previous !== studio)
    ) {
      accessEpoch.value++;
      requestedFile.value = undefined;
      resetAlerts();
      clearHealth();
      task.value = undefined;
    }
  },
);
window.addEventListener("pagehide", clearViews);
window.addEventListener("pagehide", clearHealth);
const dataset = computed(() => selected.value === "dataset");
const photoFolders = ref(false);
watch(dataset, () => {
  photoFolders.value = false;
});
const requestedPhoto = ref<string>();
function showDataset(key?: string) {
  photoFolders.value = false;
  requestedPhoto.value = key;
  show("dataset");
}
const chat = useChat(manage);
const chatting = computed(
  () =>
    (selected.value === "chat" ||
      /^(task|device|file|material)\//.test(selected.value)) &&
    manage.value === true,
);
watch(selected, (value) => {
  if (value !== "files") requestedFile.value = undefined;
});
const initialTrash = ref(false);
const taskCenter = computed(() => selected.value === "tasks" && manage.value === true);
const files = computed(() => selected.value === "files");
// Invalidate eagerly when leaving Files. A lazy computed could otherwise
// see the same grant on return and restore a previous search.
const librarySession = shallowRef<import("./fileLibrary").LibrarySession>();
watch(
  () => files.value && manage.value === true && data.value?.studioTasks && !data.value.demo
    ? data.value.libraryScope
    : undefined,
  (scope) => {
    librarySession.value = scope ? { scope, query: "" } : undefined;
  },
  { flush: "sync", immediate: true },
);
const library = computed(() => selected.value === "materials");
const settings = computed(() => selected.value === "settings");
// Keep the topology, installers and template editor off the first device
// render. Loading the editor must never interrupt the live dashboard.
const settingsPage = shallowRef<
  (typeof import("./DashboardSettings.vue"))["default"]
>();
const settingsFailed = ref(false);
let openingSettings = false;
async function loadSettings() {
  if (!settings.value || settingsPage.value || openingSettings || settingsFailed.value)
    return;
  openingSettings = true;
  try {
    settingsPage.value = (await import("./DashboardSettings.vue")).default;
  } catch {
    settingsFailed.value = true;
  } finally {
    openingSettings = false;
  }
}
watch(settings, loadSettings, { immediate: true });
// Browsers can cache a rejected dynamic import until the document changes.
function reloadDashboard() {
  window.location.reload();
}
let accessRequest: AbortController | undefined;
let retryAccess: number | undefined;
const accessUncertain = ref(false);
const readOnly = computed(() => failure.value || accessUncertain.value);
async function permissions() {
  accessRequest?.abort();
  const request = (accessRequest = new AbortController());
  retryAccess = undefined;
  try {
    const r = await fetch("/api/v1/access", {
      cache: "no-store",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(6000)]),
    });
    if (!r.ok && ![401, 403].includes(r.status)) throw Error();
    const allowed = r.ok && (await r.json()).manage === true;
    if (accessRequest === request) {
      manage.value = allowed;
      accessUncertain.value = false;
    }
  } catch {
    if (accessRequest === request) {
      // A failed refresh is not evidence of revocation. Retain the current
      // projection but pause controls until the access check succeeds.
      accessUncertain.value = true;
      if (manage.value === null) manage.value = false;
      retryAccess = performance.now() + 4000;
    }
  }
}
void permissions();
watchDashboard<Snapshot>({
  apply: update,
  disconnected() {
    failure.value = true;
    if (data.value) lostFeed();
  },
  denied() {
    accessRequest?.abort();
    accessRequest = undefined;
    retryAccess = performance.now();
    studioReady.value = false;
    registerStudioDevices([]);
    data.value = undefined;
    denied.value = true;
    clearHealth();
    manage.value = false;
    failure.value = true;
    clearViews();
  },
  checkAccess: permissions,
});
const narrow = matchMedia("(max-width: 960px)");
const mobile = ref(narrow.matches);
const sidebar = ref<HTMLElement>();
narrow.addEventListener("change", () => {
  mobile.value = narrow.matches;
});
function closeNav() {
  if (mobile.value && sidebar.value?.matches(":popover-open"))
    sidebar.value.hidePopover();
}
function back() {
  show(current.value && category.value ? category.value.path : "");
}
function show(id = "", trash = false) {
  followDevice = "";
  initialTrash.value = trash;
  closeNav();
  location.hash = id ? id.split("/").map(encodeURIComponent).join("/") : "";
  selected.value = id;
  window.scrollTo(0, 0);
}
function restore() {
  initialTrash.value = false;
  closeNav();
  try {
    const target = decodeURIComponent(location.hash.slice(1));
    if (target !== selected.value) followDevice = "";
    selected.value = target;
  } catch {
    selected.value = "";
  }
}
restore();
window.addEventListener("hashchange", restore);
window.addEventListener("keydown", (e) => {
  if (
    e.key === "Escape" &&
    !document.querySelector("dialog[open], #printer-alerts:popover-open") &&
    !(mobile.value && sidebar.value?.matches(":popover-open")) &&
    selected.value
  )
    back();
});
const deviceGroup = (device: Device) => device.categoryId ?? device.kind;
const categories = computed(() => {
  const labels = new Map([
    ["3d", "3D 打印机"],
    ["photo", "照片打印机"],
  ]);
  for (const d of data.value?.devices ?? []) {
    if (d.categoryId && d.categoryLabel && !labels.has(d.categoryId))
      labels.set(d.categoryId, d.categoryLabel);
  }
  return Array.from(labels, ([kind, label]) => ({
    kind,
    label,
    icon: kindIcon(kind),
    path: "type/" + kind,
  }));
});
const category = computed(() => {
  const group = categories.value.find(
    (g) => selected.value === g.path || selected.value.startsWith(g.path + "/"),
  );
  if (group) return group;
  // Never show unrelated devices for a saved link to a removed custom category.
  const prior = selected.value.match(/^type\/(group-[a-f0-9]{16}|cnc)(?:\/|$)/);
  return prior
    ? { kind: prior[1], label: "设备", path: "type/" + prior[1] }
    : undefined;
});
const groups = computed(() =>
  categories.value
    .map((g) => ({
      ...g,
      devices: distinct.value.filter((p) => deviceGroup(p) === g.kind),
    }))
    .filter((g) => g.devices.length),
);
const visibleDevices = computed(() =>
  category.value
    ? (groups.value.find((g) => g.kind === category.value?.kind)?.devices ?? [])
    : distinct.value,
);
const current = computed(() =>
  displayDevices.value.find(
    (p) =>
      !files.value &&
      !taskCenter.value &&
      !dataset.value &&
      (!category.value || deviceGroup(p) === category.value.kind) &&
      selected.value ===
        (category.value ? category.value.path + "/" + p.id : p.id),
  ),
);
watch(current, (row, previous) => {
  const origin = row ?? previous;
  if (!origin || (!row && selected.value !== devicePath(origin)) || readOnly.value ||
      (origin.id !== followDevice && !row?.alternateOf && !origin.entityId) ||
      (row?.online && row.meshOnline !== false && !row.alternateOf)) return;
  // Changing a path must not change the destination of an ongoing operation.
  if (task.value || document.querySelector("dialog[open], [role='dialog'][data-state='open'], [aria-busy='true'], [data-queue-editing]")) {
    followDevice = "";
    return;
  }
  const next = distinct.value.find((d) =>
    d.kind === origin.kind && d.id !== origin.id && d.online && d.meshOnline !== false &&
    (origin.entityId ? d.entityId === origin.entityId :
      origin.studioPhysical ? d.studioPhysical === origin.studioPhysical :
      row?.alternateOf === d.id && row.connections?.some(c => c.id === d.id && c.online) &&
      d.connections?.some(c => c.id === row.id)));
  if (!next) return;
  const target = devicePath(next);
  history.replaceState(history.state, "", "#" + target.split("/").map(encodeURIComponent).join("/"));
  followDevice = next.id;
  selected.value = target;
});
const overviewTitle = computed(() =>
  category.value ? category.value.label + "总览" : "总览",
);
watchEffect(() => {
  const page = taskCenter.value ? "任务中心" : chatting.value
    ? "聊天"
    : settings.value
      ? "设置"
      : dataset.value
        ? "数据集"
        : files.value
          ? "文件"
          : library.value
            ? "耗材库"
            : (current.value?.name ?? overviewTitle.value);
  const icon = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
  if (icon) icon.href = brand.value.logo || "/mark.svg";
  document.title = brand.value.revision
    ? brand.value.name + " · " + page
    : page;
});
function devicePath(p: Device) {
  return category.value && category.value.kind === deviceGroup(p)
      ? category.value.path + "/" + p.id
      : p.id === "files" || p.id === "dataset" || p.id === "tasks"
        ? "type/" + deviceGroup(p) + "/" + p.id
        : p.id;
}
function openDevice(p: Device) {
  show(devicePath(p));
  followDevice = p.id;
}
const folded = ref<Record<string, boolean>>({});
watch(
  categories,
  (entries) => {
    for (const { kind } of entries) {
      if (kind in folded.value) continue;
      try {
        folded.value[kind] =
          localStorage.getItem("labtender.fold." + kind) === "1";
      } catch {
        folded.value[kind] = false;
      }
    }
  },
  { immediate: true },
);
function toggleGroup(kind: string) {
  folded.value[kind] = !folded.value[kind];
  try {
    localStorage.setItem(
      "labtender.fold." + kind,
      folded.value[kind] ? "1" : "0",
    );
  } catch {}
}
const overview = computed(
  () =>
    !category.value &&
    !current.value &&
    !chatting.value &&
    !settings.value &&
    !taskCenter.value &&
    !library.value &&
    !files.value &&
    !dataset.value,
);
const collapsedSections = ref<Record<string, boolean>>({});
const wasWorking = (p: Device) =>
  ["RUNNING", "PAUSE", "PREPARE", "SLICING"].includes(p.lastState ?? "");
const working = (p: Device) =>
  (p.online && active(p)) || (p.telemetryOnly && wasWorking(p));
const waiting = (p: Device) => !p.telemetryOnly && staleDevice(p);
const deviceSummary = computed(() => {
  const devices = distinct.value;
  const connected = devices.filter((p) => p.online && !outdated(p)).length;
  const passive = devices.filter((p) => p.telemetryOnly).length;
  if (devices.length && devices.every(waiting)) return devices.length + " 待更新";
  if (!passive) return connected + " / " + devices.length + " 在线";
  return (connected ? connected + " 在线 · " : "") + passive + " 只读";
});
const readOnlyCount = computed(() =>
  visibleDevices.value.filter((p) => p.telemetryOnly).length,
);
const overviewSections = computed(() => {
  const running: Device[] = [],
    attention: Device[] = [],
    pending: Device[] = [];
  for (const p of visibleDevices.value) {
    if (waiting(p) && (wasWorking(p) || p.studioPending === "uncertain")) pending.push(p);
    else if (issue(p)) attention.push(p);
    else if (working(p)) running.push(p);
  }
  return [
    { id: "running", name: "进行中", items: running },
    { id: "attention", name: "需关注", items: attention },
    { id: "waiting", name: "待更新", items: pending },
  ].filter((group) => group.items.length);
});
function outdated(p: Device) {
  return failure.value || p.meshOnline === false || p.connection === "stale" ||
    (p.meshQuality?.age ?? 0) >= 10;
}
function showProgress(p: Device) {
  return p.kind === "3d" && p.online && active(p) && !outdated(p) &&
    p.progress != null && Number.isFinite(p.progress);
}
function entryStatus(p: Device) {
  if (p.studioPending === "uncertain" && (outdated(p) || !p.online))
    return "发送待核对";
  if (p.telemetryOnly) return status(p);
  if (outdated(p)) return "待更新";
  const label = status(p);
  const fault = p.online && issue(p) && !["PAUSE", "FAILED", "STOPPED"].includes(p.state);
  return label + (showProgress(p) ? " " + p.progress + "%" : "") + (fault ? " · 异常" : "") +
    (p.studioPending === "uncertain" ? " · 发送待核对" : "");
}
function hint(p: Device) {
  if (p.telemetryOnly && p.progress != null && ["RUNNING", "PAUSE"].includes(p.lastState ?? ""))
    return p.progress + "%";
  if (outdated(p) || !p.online) return freshness(p) || updatedAt(p.updated);
  if (p.kind === "generic") {
    const metric = p.metrics?.find((m) => m.value != null);
    return metric ? metric.label + " " + formatReading(metric) : "";
  }
  if (p.kind === "photo")
    return "队列 " + (p.queue ?? "—") + " · 色带 " + ribbon(p);
  if (p.state !== "RUNNING" || p.minutes == null || !Number.isFinite(p.minutes) || p.minutes < 0)
    return "";
  if (p.minutes < 1) return "剩不到 1 分钟";
  const hours = Math.floor(p.minutes / 60), minutes = Math.floor(p.minutes % 60);
  return "剩 " + [hours ? hours + " 小时" : "", minutes ? minutes + " 分" : ""].filter(Boolean).join(" ");
}
</script>
<template>
  <div class="shell" :class="{ dark }">
    <aside id="navigation" ref="sidebar" :popover="mobile ? 'auto' : undefined">
      <div class="brand">
        <img :src="brand.logo || '/mark.svg'" width="32" height="32" alt="" />
        <div class="brand-label">
          <span :title="brand.name">{{ brand.name }}</span>
        </div>
        <small v-if="data?.demo && !mobile && current?.kind !== '3d'"
          >模拟数据</small
        >
        <button
          v-if="mobile"
          class="close-nav push"
          aria-label="关闭菜单"
          @click="closeNav"
        >
          <X />
        </button>
      </div>
      <nav class="primary-nav" aria-label="主导航">
        <button
          class="navlink"
          :class="{ chosen: overview }"
          :aria-current="overview ? 'page' : undefined"
          @click="show()"
        >
          <LayoutDashboard />总览
        </button>
        <button
          v-if="manage && (data?.studioTasks || (!data?.demo && distinct.some(d => d.kind === '3d')))"
          class="navlink"
          :class="{ chosen: taskCenter }"
          :aria-current="taskCenter ? 'page' : undefined"
          @click="show('tasks')"
        >
          <ListChecks />任务中心
        </button>
        <button
          class="navlink"
          :class="{ chosen: library }"
          :aria-current="library ? 'page' : undefined"
          @click="show('materials')"
        >
          <Spool />耗材库
        </button>
        <button
          class="navlink"
          :class="{ chosen: files || dataset }"
          :aria-current="files || dataset ? 'page' : undefined"
          @click="show('files')"
        >
          <FolderOpen />文件
        </button>
        <button
          v-if="manage"
          class="navlink"
          :class="{ chosen: chatting }"
          :aria-current="chatting ? 'page' : undefined"
          @click="show('chat')"
        >
          <MessageCircle />聊天
          <b
            v-if="chat.unread.value"
            class="ml-auto rounded-full bg-red-500 px-2 text-xs text-white"
            >{{ chat.unread.value > 99 ? "99+" : chat.unread.value }}</b
          >
        </button>
      </nav>
      <div v-if="data && groups.length" class="device-heading">
        <span>设备</span>
        <span v-if="failure">{{ updatedAt(data.timestamp) }}</span>
        <span v-else-if="overview || category || current">{{ deviceSummary }}</span>
      </div>
      <nav class="device-nav" aria-label="按类型浏览设备">
        <div class="group" v-for="group in groups" :key="group.kind">
          <div
            class="type-row"
            :class="{
              chosen: category?.kind === group.kind && !current,
              'contains-current':
                folded[group.kind] &&
                current &&
                deviceGroup(current) === group.kind,
            }"
          >
            <button
              class="row type-link"
              :aria-label="group.label + '总览'"
              :aria-current="
                category?.kind === group.kind && !current ? 'page' : undefined
              "
              @click="show(group.path)"
            >
              <component :is="group.icon" /><span class="group-name">{{
                group.label
              }}</span
              ><span class="type-count">{{ group.devices.length }}</span>
            </button>
            <button
              class="type-toggle"
              :aria-label="(folded[group.kind] ? '展开' : '收起') + group.label"
              :aria-expanded="!folded[group.kind]"
              :aria-controls="'list-' + group.kind"
              @click="toggleGroup(group.kind)"
            >
              <ChevronRight />
            </button>
          </div>
          <div
            class="type-items"
            :id="'list-' + group.kind"
            :inert="folded[group.kind]"
          >
            <div>
              <button
                v-for="p in group.devices"
                :key="p.entityId ?? p.id"
                class="navlink entry"
                :data-tone="outdated(p) ? 'neutral' : deviceTone(p)"
                :class="{
                  chosen: (current?.alternateOf ?? current?.id) === p.id,
                  offline: !p.online || outdated(p),
                }"
                :aria-current="
                  (current?.alternateOf ?? current?.id) === p.id
                    ? 'page'
                    : undefined
                "
                @click="openDevice(p)"
              >
                <b class="entry-name"><span :title="p.name"><span class="entry-device">{{ p.name }}</span></span></b>
                <span class="entry-meta">
                  <span class="entry-state">
                    <i
                      :class="{
                        attention: p.studioPending === 'uncertain' || (!outdated(p) && issue(p)),
                        neutral: outdated(p) || neutral(p),
                      }"
                    />
                    {{ entryStatus(p) }}
                  </span>
                  <span
                    class="entry-hint"
                    :title="p.online && !outdated(p) && eta(p) ? eta(p) + ' 完成' : undefined"
                  >{{ hint(p) }}</span>
                </span>
                <Progress
                  v-if="showProgress(p)"
                  class="track"
                  aria-hidden="true"
                  :model-value="p.progress ?? 0"
                />
              </button>
            </div>
          </div>
        </div>
      </nav>
      <div class="nav-footer">
        <button
          class="navlink"
          :class="{ chosen: settings }"
          :aria-current="settings ? 'page' : undefined"
          @click="show('settings')"
        >
          <SlidersHorizontal />设置
        </button>
      </div>
    </aside>
    <PrinterDetail
      v-if="data && current?.kind === '3d'"
      :key="accessEpoch"
      :disconnected="readOnly || !!current.telemetryOnly"
      :device="current"
      @queue="updateQueue"
      :demo="data.demo"
      :manage="!readOnly && manage === true && !current.telemetryOnly && current.meshOnline !== false"
      :eta="eta(current)"
      :now="data.timestamp"
      :back-label="category ? '返回' + category.label + '总览' : '返回总览'"
      @back="back"
      @tasks="show('tasks')"
    />
    <main v-else>
      <header v-if="mobile" class="row">
        <button class="mobile" aria-label="设备导航" popovertarget="navigation">
          <Menu /><img
            :src="brand.logo || '/mark.svg'"
            width="24"
            height="24"
            alt=""
          /><span>{{ brand.name }}</span>
        </button>
        <small v-if="data?.demo">模拟数据</small>
        <button
          class="icon mobile-settings"
          :aria-label="library || files || dataset ? '返回总览' : '耗材库'"
          @click="show(library || files || dataset ? '' : 'materials')"
        >
          <ArrowLeft v-if="library || files || dataset" /><Spool
            v-else
          /></button
        ><button
          class="icon mobile-settings"
          :aria-label="settings ? '返回总览' : '设置'"
          @click="show(settings ? '' : 'settings')"
        >
          <ArrowLeft v-if="settings" /><SlidersHorizontal v-else />
        </button>
      </header>
      <div
        class="content"
        :key="selected + '/' + (settings ? 0 : accessEpoch)"
        :class="{ overview: !selected }"
      >
        <ChatBoard
          v-if="chatting"
          :chat="chat"
          :link="selected" :nodes="readable" :connections="catalogKey" :offline="readOnly" :catalog-devices="distinct" :eta="eta"
          :devices="displayDevices"
          @task="task = $event"
          @show="show"
          @file="
            (sha) => {
              requestedFile = sha;
              show('files');
            }
          "
        />
        <StudioTasks v-else-if="taskCenter" :key="Number(!!data?.studioTasks)" :devices="displayDevices" :offline="readOnly" @task="task = $event"
          @open="openDevice" @files="show('files')" @settings="show('settings')" />
        <Materials
          v-else-if="library"
          :manage="manage === true"
          :nodes="readable"
          :connections="catalogKey"
          :offline="readOnly"
        />
        <template v-else-if="dataset">
          <template v-if="manage && data && !data.demo">
            <div class="row title"><h1>文件</h1></div>
            <FileTabs
              pane="dataset"
              @select="
                (id) =>
                  id === 'dataset'
                    ? showDataset()
                    : show('files', id === 'trash')
              "
            />
            <StudioPhotos
              :key="photoFolders ? 'folders' : 'studio'"
              :mode="photoFolders ? 'files' : 'studio'"
              :initial="photoFolders ? undefined : requestedPhoto"
              :offline="readOnly"
              @folders="photoFolders = true"
              @dataset="showDataset"
              :connections="catalogKey"
            />
          </template>
          <Card as="section" size="panel" v-else>
            {{
              manage === null || (manage && !data && !failure)
                ? "正在检查管理权限…"
                : failure && !data
                  ? "暂时无法读取数据集"
                  : "暂无权限查看工作室数据集"
            }}
          </Card>
        </template>
        <Files
          v-else-if="files"
          :session="librarySession"
          :access-pending="!failure && (!data || manage === null)"
          :requested-file="requestedFile"
          :initial-trash="initialTrash"
          @dataset="showDataset()"
          :manage="manage === true && !!data && !data.demo"
          :devices="displayDevices"
          :connections="catalogKey"
          @queue="updateQueue"
          :offline="readOnly"
          @task="task = $event"
        />
        <template v-else-if="settings">
          <component
            v-if="settingsPage && manage !== null"
            :is="settingsPage"
            :manage="manage"
            :devices="displayDevices"
            :demo="data?.demo"
            @inspect="show"
          />
          <Card as="section" size="panel" v-else-if="settingsFailed" role="alert">
            暂时无法打开设置。
            <Button variant="link" @click="reloadDashboard">重新加载看板</Button>
          </Card>
          <Card as="section" size="panel" v-else role="status">
            {{ manage === null ? "正在检查管理权限…" : "正在加载设置…" }}
          </Card>
        </template>
        <Alert v-else-if="!data && (denied || unavailable)" class="device-note border-border">
          <AlertDescription>
            {{ denied ? "访问权限已失效，请重新授权。" : "暂时无法读取设备状态。" }}
            <Button variant="link" size="inline" @click="reloadDashboard">重新加载</Button>
          </AlertDescription>
        </Alert>
        <Card as="section" size="panel" v-else-if="!data" role="status">
          <div class="device-note">
            <LoaderCircle class="spin" aria-hidden="true" />正在获取设备状态…
          </div>
          <div aria-hidden="true" class="mt-5 grid gap-3">
            <Skeleton class="h-4 w-1/3" />
            <Skeleton class="h-3 w-2/3" />
          </div>
        </Card>
        <template v-else>
          <template v-if="!current">
            <div class="row title">
              <Button
                variant="ghost"
                size="icon"
                v-if="category"
                class="icon"
                aria-label="返回总览"
                @click="show()"
              >
                <ArrowLeft />
              </Button>
              <h1>{{ overviewTitle }}</h1>
              <small v-if="failure" class="muted">{{ updatedAt(data.timestamp) }}</small>
              <div v-else-if="visibleDevices.length && visibleDevices.every(waiting)" class="summary">
                <span data-tone="neutral"><b>{{ visibleDevices.length }}</b> 待更新</span>
              </div>
              <div v-else-if="visibleDevices.length" class="summary">
                <span v-if="readOnlyCount < visibleDevices.length" data-tone="ready"
                  ><b
                    >{{ visibleDevices.filter((p) => p.online).length }} /
                    {{ visibleDevices.length }}</b
                  >
                  在线</span
                ><span v-if="readOnlyCount" data-tone="neutral"><b>{{ readOnlyCount }}</b> 只读</span
                ><span
                  data-tone="printing"
                  v-if="
                    visibleDevices.some(
                      (p) =>
                        p.kind === '3d' || p.kind === 'photo' || working(p),
                    )
                  "
                >
                  <b>{{ visibleDevices.filter(working).length }}</b>
                  工作中</span
                ><span
                  v-if="!readOnlyCount || visibleDevices.some(issue)"
                  :data-tone="
                    visibleDevices.some(issue) ? 'offline' : 'neutral'
                  "
                  :class="{ attention: visibleDevices.some(issue) }"
                  ><b>{{ visibleDevices.filter(issue).length }}</b> 需关注</span
                >
              </div>
            </div>
            <Card
              as="section"
              size="panel"
              v-if="!visibleDevices.length"
              class="device-note empty-devices"
            >
              <LayoutGrid aria-hidden="true" />
              <span>{{ category ? "该类型暂无设备" : "还没有配置设备" }}</span>
              <Button variant="soft" v-if="manage" @click="show('settings')">
                前往工作室设置
              </Button>
            </Card>
            <SoftwareUpdate v-if="overview && manage && !failure" summary />
            <TaskGantt
              v-if="overview"
              :disconnected="readOnly"
              :devices="visibleDevices"
              :now="data.timestamp"
              @select="openDevice"
              @task="task = $event"
            />
            <template v-if="overview">
              <StudioReport
                :manage="!readOnly && manage === true && !data.demo"
                :devices="displayDevices"
                :now="data.timestamp"
              />
              <FoldGroup
                v-for="section in overviewSections"
                :key="section.id"
                class="device-group"
                :panel="'overview-' + section.id"
                :name="section.name"
                :count="section.items.length"
                unit="台"
                :collapsed="!!collapsedSections[section.id]"
                @toggle="
                  collapsedSections[section.id] = !collapsedSections[section.id]
                "
              >
                <div class="device-grid">
                  <DeviceCard
                    v-for="p in section.items"
                    :key="p.id"
                    :device="p"
                    :eta="eta(p)"
                    @click="openDevice(p)"
                  />
                </div>
              </FoldGroup>
              <PendingPhotos
                v-if="manage && !failure"
                :devices="visibleDevices"
              />
            </template>
            <div v-else class="device-grid">
              <DeviceCard
                v-for="p in visibleDevices"
                :key="p.id"
                :device="p"
                :eta="eta(p)"
                @click="openDevice(p)"
              />
            </div>
          </template>
          <template v-else>
            <div class="row title">
              <Button
                variant="ghost"
                size="icon"
                class="icon"
                :aria-label="
                  category ? '返回' + category.label + '总览' : '返回总览'
                "
                @click="back()"
              >
                <ArrowLeft />
              </Button>
              <div v-if="current.kind === 'photo'" class="row photo-identity">
                <h1>{{ current.name }}</h1>
                <DeviceBadge :device="current" />
              </div>
              <template v-else>
                <h1>{{ current.name }}</h1>
                <DeviceBadge :device="current" />
              </template>
              <NewJobButton
                v-if="
                  current.kind === 'photo' &&
                  !current.telemetryOnly &&
                  !failure &&
                  manage &&
                  current.meshOnline !== false &&
                  !data.demo
                "
                :key="current.id"
                :device="current"
              />
              <span v-if="current.kind === 'generic'" class="push muted"
                >{{ updatedAt(current.updated) }}</span
              >
            </div>
            <div v-if="staleDevice(current)" class="text-sm text-muted-foreground mb-gutter">
              {{ freshness(current) }} · 暂不可操作
            </div>
            <Card
              as="section"
              size="panel"
              v-if="current.kind === 'generic'"
              class="generic-detail"
            >
              <h3 class="row"><Activity />{{ current.templateName }}</h3>
              <p class="muted">
                {{ current.categoryLabel }} · 每
                {{ current.interval }} 秒读取一次
              </p>
              <p v-if="!current.online && current.errors.length" class="error" role="alert">
                {{ current.errors[0] }}
              </p>
              <MetricList :items="current.metrics ?? []" />
            </Card>
            <div
              v-else-if="current.kind === 'photo'"
              class="workspace printer-workspace photo-details"
              :class="{ 'tasks-only': !current.panels.length }"
            >
              <PhotoTasks
                :key="current.id"
                :device="current.id"
                :device-name="current.name"
                :jobs="current.photoJobs"
                :online="current.online"
                :error="current.jobsError"
                :printing="current.state === 'RUNNING'"
              />
              <div v-if="current.panels.length" class="stack">
                <Card
                  as="section"
                  size="panel"
                  v-if="current.panels.includes('queue')"
                >
                  <h3 class="row"><ListChecks aria-hidden="true" />打印队列</h3>
                  <p v-if="!current.online && !staleDevice(current)" class="error">设备未连接</p>
                  <p
                    v-else-if="
                      current.message &&
                      !['Ready', 'Printing'].includes(current.message)
                    "
                    class="muted"
                  >
                    {{ current.message }}
                  </p>
                  <p v-for="e in current.errors" :key="e" class="error">
                    {{ e }}
                  </p>
                  <div class="tray">
                    接收任务<b class="push">{{
                      current.accepting == null
                        ? "未知"
                        : current.accepting
                          ? "是"
                          : "否"
                    }}</b>
                  </div>
                  <div class="tray">
                    排队数量<b class="push">{{ current.queue ?? "—" }}</b>
                  </div>
                </Card>
                <Card
                  as="section"
                  size="panel"
                  v-if="current.panels.includes('media')"
                >
                  <h3 class="row">
                    <PhotoIcon aria-hidden="true" />介质与耗材
                  </h3>
                  <div class="tray">
                    相纸规格<b class="push">{{ media(current) }}</b>
                  </div>
                  <div class="tray">
                    默认分辨率<b class="push">{{
                      current.resolution || "未知"
                    }}</b>
                  </div>
                  <div class="tray">
                    色带<b class="push">{{ ribbon(current) }}</b>
                  </div>
                </Card>
              </div>
            </div>
          </template>
        </template>
      </div>
    </main>
    <div v-if="interruptedAction" role="alert"
      class="fixed z-50 bottom-4 left-1/2 -translate-x-1/2 w-[min(92vw,31rem)] rounded-xl p-4 bg-card border border-border shadow-lg flex items-center gap-3 text-sm">
      <span class="flex-1">{{ interruptedAction }}</span>
      <Button size="sm" variant="outline" @click="interruptedAction = ''">已核对</Button>
    </div>
    <TaskViewer
      v-if="task"
      :target="task"
      :disconnected="readOnly || !!taskDevice?.telemetryOnly || taskDevice?.meshOnline === false"
      :device="taskDevice"
      :eta="taskDevice ? eta(taskDevice) : ''"
      :manage="!!manage && !readOnly && !taskDevice?.telemetryOnly && !!data && !data.demo"
      @queue="updateQueue"
      @close="task = undefined"
    />
  </div>
</template>
