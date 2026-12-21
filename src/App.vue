<script setup lang="ts">
import ChatBoard from "./ChatBoard.vue";
import { useChat } from "./chat";
import { MessageCircle } from "@lucide/vue";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { lastSnapshot } from "./devices";
import SoftwareUpdate from "./SoftwareUpdate.vue";
import { computed, ref, shallowRef, watch, watchEffect } from "vue";
import {
  Wifi,
  WifiHigh,
  WifiLow,
  WifiZero,
  Menu,
  X,
  SlidersHorizontal,
  ChevronRight,
  Activity,
  LoaderCircle,
  LayoutGrid,
  FolderOpen,
  Radio,
  WifiOff,
  ListChecks,
  Image as PhotoIcon,
} from "@lucide/vue";
import { Spool } from "@lucide/vue";
import MetricList from "./MetricList.vue";
import { formatReading, kindIcon } from "./templates";
import PendingPhotos from "./PendingPhotos.vue";
import FoldGroup from "./FoldGroup.vue";
import Materials from "./Materials.vue";
import FileTabs from "./FileTabs.vue";
import Files from "./Files.vue";
import StudioPhotos from "./StudioPhotos.vue";
import { dark } from "./theme";
import CncArt from "./CncArt.vue";
import DeviceCard from "./DeviceCard.vue";
import StudioReport from "./StudioReport.vue";
import StudioStatus from "./StudioStatus.vue";
import TaskGantt from "./TaskGantt.vue";
import TaskViewer from "./TaskViewer.vue";
import type { TaskTarget } from "./taskDetails";
import DeviceConnections from "./DeviceConnections.vue";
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
  hasFaultMessage,
  neutral,
  time,
} from "./devices";
import { LayoutDashboard, ArrowLeft } from "@lucide/vue";
import "./style.css";
import "./sidebar.css";
import { observeAlerts } from "./browserAlerts";
import type { SharedNode } from "./mesh";
import { clearViews, setViewScope } from "./viewCache";
import { watchDashboard } from "./dashboardStream";
type Snapshot = {
  sharedNodes?: SharedNode[];
  snapshotNodes?: SharedNode[];
  viewScope?: string;
  viewPending?: string[];
  hostName?: string;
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
const displayDevices = computed(() => {
  const devices = data.value?.devices ?? [];
  if (!failure.value) return devices;
  return devices.map((d): Device => ({
    id: d.id,
    name: d.name,
    model: d.model,
    kind: d.kind,
    alternateOf: d.alternateOf,
    meshHost: d.meshHost,
    meshNode: d.meshNode,
    meshOnline: d.meshNode ? false : undefined,
    nativeName: d.nativeName,
    categoryId: d.categoryId,
    categoryLabel: d.categoryLabel,
    templateId: d.templateId,
    templateName: d.templateName,
    state: "OFFLINE",
    online: false,
    connection: "stale",
    canReprint: false,
    lastState: d.lastState ?? d.state,
    progress: d.progress,
    updated: d.updated,
    task: null,
    layer: null,
    layers: null,
    minutes: null,
    errors: [],
    panels: [],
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
const task = ref<TaskTarget>();
const taskDevice = computed(() =>
  displayDevices.value.find((d) => d.id === task.value?.device),
);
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
  if (device && queue.revision > (device.printQueue?.revision ?? -1)) {
    device.printQueue = queue;
    for (const row of data.value?.devices ?? []) {
      const route = row.connections?.find((c) => c.id === id);
      if (route) route.waiting = queue.items.length;
    }
  }
}
function update(v: Snapshot) {
  if (!data.value || v.timestamp >= data.value.timestamp) {
    // A snapshot taken before a management reply can arrive afterwards.
    const previous =
      v.viewScope === data.value?.viewScope ? data.value : undefined;
    for (const device of v.devices) {
      const prior = previous?.devices.find(
        (d) => d.id === device.id,
      )?.printQueue;
      if (
        prior &&
        device.printQueue &&
        prior.revision > device.printQueue.revision
      )
        device.printQueue = prior;
    }
    observeAlerts(v.devices);
    data.value = v;
    syncBrand(v.brandingRevision);
    failure.value = false;
    if (retryAccess && Date.now() >= retryAccess) void permissions();
  }
}
watch(failure, (offline) => {
  if (offline) task.value = undefined;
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
watch(
  [() => data.value?.viewScope, manage],
  ([next, allowed], [old, prior]) => {
    if ((old && old !== next) || (prior === true && allowed === false)) {
      accessEpoch.value++;
      task.value = undefined;
    }
  },
);
window.addEventListener("pagehide", clearViews);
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
const requestedFile = ref<string>();
watch(selected, (value) => {
  if (value !== "files") requestedFile.value = undefined;
});
const initialTrash = ref(false);
const files = computed(() => selected.value === "files");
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
let retryAccess = 0;
async function permissions() {
  accessRequest?.abort();
  const request = (accessRequest = new AbortController());
  retryAccess = 0;
  try {
    const r = await fetch("/api/v1/access", {
      cache: "no-store",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(6000)]),
    });
    if (!r.ok && ![401, 403].includes(r.status)) throw Error();
    const allowed = r.ok && (await r.json()).manage === true;
    if (accessRequest === request) manage.value = allowed;
  } catch {
    if (accessRequest === request) {
      manage.value = false;
      retryAccess = Date.now() + 4000;
    }
  }
}
void permissions();
watchDashboard<Snapshot>({
  apply: update,
  disconnected() {
    failure.value = true;
  },
  denied() {
    accessRequest?.abort();
    accessRequest = undefined;
    retryAccess = Date.now();
    data.value = undefined;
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
    selected.value = decodeURIComponent(location.hash.slice(1));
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
function wifiIcon(dbm: number) {
  return dbm >= -55
    ? Wifi
    : dbm >= -67
      ? WifiHigh
      : dbm >= -77
        ? WifiLow
        : WifiZero;
}
const deviceGroup = (device: Device) => device.categoryId ?? device.kind;
const categories = computed(() => {
  const labels = new Map([
    ["3d", "3D 打印机"],
    ["photo", "照片打印机"],
    ["cnc", "数控机床"],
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
  const prior = selected.value.match(/^type\/(group-[a-f0-9]{16})(?:\/|$)/);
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
      !dataset.value &&
      (!category.value || deviceGroup(p) === category.value.kind) &&
      selected.value ===
        (category.value ? category.value.path + "/" + p.id : p.id),
  ),
);
const overviewTitle = computed(() =>
  category.value ? category.value.label + "总览" : "总览",
);
watchEffect(() => {
  const page = chatting.value
    ? "聊天"
    : settings.value
      ? "选项"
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
function openDevice(p: Device) {
  show(
    category.value && category.value.kind === deviceGroup(p)
      ? category.value.path + "/" + p.id
      : p.id === "files" || p.id === "dataset"
        ? "type/" + deviceGroup(p) + "/" + p.id
        : p.id,
  );
}
function connectDevice(id: string) {
  const row = data.value?.devices.find((p) => p.id === id);
  if (row && current.value?.connections?.some((c) => c.id === id)) {
    openDevice(row);
  }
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
    !library.value &&
    !files.value &&
    !dataset.value,
);
const collapsedSections = ref<Record<string, boolean>>({});
const working = (p: Device) =>
  p.online &&
  (active(p) || (p.kind === "cnc" && /^(run|running|busy)$/i.test(p.state)));
const overviewSections = computed(() => {
  const running: Device[] = [],
    attention: Device[] = [];
  for (const p of visibleDevices.value) {
    if (issue(p)) attention.push(p);
    else if (working(p)) running.push(p);
  }
  return [
    { id: "running", name: "进行中", items: running },
    { id: "attention", name: "需关注", items: attention },
  ].filter((group) => group.items.length);
});
function entryStatus(p: Device) {
  if (failure.value) return "未知";
  const label = status(p);
  return p.online && p.kind === "3d" && active(p) && p.progress != null
    ? label + " " + p.progress + "%"
    : label;
}
function hint(p: Device) {
  if (failure.value) return "";
  if (p.meshOnline === false && p.lastState) return lastSnapshot(p);
  if (p.meshOnline && p.meshQuality?.slow)
    return "网络较慢 · " + p.meshQuality.age + " 秒前";
  if (!p.online) return p.updated ? "上次上报 " + time(p.updated) : "暂无上报";
  if (p.kind === "generic") {
    const metric = p.metrics?.find((m) => m.value != null);
    return metric ? metric.label + " " + formatReading(metric) : "";
  }
  if (p.kind === "cnc") return "上报 " + time(p.updated);
  if (p.kind === "photo")
    return "队列 " + (p.queue ?? "—") + " · 色带 " + ribbon(p);
  const finish = eta(p);
  if (finish) return finish + " 完成";
  return p.state !== "FAILED" && hasFaultMessage(p) ? "有异常" : "";
}
</script>
<template>
  <div class="shell" :class="{ dark }">
    <aside id="navigation" ref="sidebar" :popover="mobile ? 'auto' : undefined">
      <div class="brand">
        <img :src="brand.logo || '/mark.svg'" width="32" height="32" alt="" />
        <div class="brand-label">
          <span :title="brand.name">{{ brand.name }}</span>
          <div v-if="data?.hostName" class="brand-host" :title="data.hostName">
            {{ data.hostName }}
          </div>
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
        <span v-if="failure">看板已断开</span>
        <span v-else
          >{{ distinct.filter((p) => p.online).length }} /
          {{ distinct.length }} 在线</span
        >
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
                :key="p.id"
                class="navlink entry"
                :data-tone="failure ? 'offline' : deviceTone(p)"
                :class="{
                  chosen: (current?.alternateOf ?? current?.id) === p.id,
                  offline: !p.online || failure,
                }"
                :aria-current="
                  (current?.alternateOf ?? current?.id) === p.id
                    ? 'page'
                    : undefined
                "
                @click="openDevice(p)"
              >
                <b class="entry-name"
                  ><span :title="p.name">
                    <span class="entry-device">{{
                      p.nativeName ?? p.name
                    }}</span>
                    <span
                      v-if="p.meshHost"
                      class="entry-host"
                      :title="p.meshHost"
                      >{{ p.meshHost }}</span
                    >
                  </span>
                  <span
                    v-if="p.online && !failure && p.readings?.wifiDbm != null"
                    class="signal push"
                    role="img"
                    :title="'Wi-Fi ' + p.readings.wifiDbm + ' dBm'"
                    :aria-label="'Wi-Fi ' + p.readings.wifiDbm + ' dBm'"
                  >
                    <Wifi aria-hidden="true" class="signal-track" />
                    <component
                      :is="wifiIcon(p.readings.wifiDbm)"
                      aria-hidden="true"
                    /> </span
                ></b>
                <span class="entry-meta">
                  <span class="entry-state">
                    <i
                      :class="{
                        attention: issue(p) || failure,
                        neutral: !failure && neutral(p),
                      }"
                    />
                    {{ entryStatus(p) }}
                  </span>
                  <span class="entry-hint">{{ hint(p) }}</span>
                </span>
                <Progress
                  v-if="p.kind === '3d' && p.online && active(p) && !failure"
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
          <SlidersHorizontal />选项
        </button>
      </div>
    </aside>
    <PrinterDetail
      v-if="data && current?.kind === '3d'"
      :key="accessEpoch"
      :disconnected="failure"
      :device="current"
      :via="shared.find((n) => n.nodeId === current?.meshVia)?.name"
      @queue="updateQueue"
      :demo="data.demo"
      :manage="!failure && manage === true && current.meshOnline !== false"
      :eta="eta(current)"
      :now="data.timestamp"
      :back-label="category ? '返回' + category.label + '总览' : '返回总览'"
      @back="back"
      @connect="connectDevice"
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
          :aria-label="settings ? '返回总览' : '选项'"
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
          :link="selected" :nodes="readable" :connections="catalogKey" :offline="failure" :catalog-devices="distinct" :eta="eta"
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
        <Materials
          v-else-if="library"
          :manage="manage === true"
          :nodes="readable"
          :connections="catalogKey"
          :offline="failure"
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
              :offline="failure"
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
                  ? "看板正在重连，暂时无法读取数据集"
                  : "此连接无法访问工作室数据集"
            }}
          </Card>
        </template>
        <Files
          v-else-if="files"
          :access-pending="!failure && (!data || manage === null)"
          :requested-file="requestedFile"
          :initial-trash="initialTrash"
          @dataset="showDataset()"
          :manage="manage === true && !!data && !data.demo"
          :devices="displayDevices"
          :connections="catalogKey"
          @queue="updateQueue"
          :offline="failure"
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
            选项未能加载，请检查连接。
            <Button variant="link" @click="reloadDashboard">重新加载看板</Button>
          </Card>
          <Card as="section" size="panel" v-else role="status">
            {{ manage === null ? "正在检查管理权限…" : "正在加载选项…" }}
          </Card>
        </template>
        <Alert v-else-if="failure && !data" class="device-note border-border">
          <WifiOff aria-hidden="true" />
          <AlertDescription>看板连接中断，正在尝试重新连接…</AlertDescription>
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
          <Alert v-if="failure" class="device-note border-border">
            <WifiOff aria-hidden="true" />
            <AlertDescription
              >看板正在重连 · 上次同步 {{ time(data.timestamp) }} ·
              暂不可操作</AlertDescription
            >
          </Alert>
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
              <StudioStatus
                v-if="overview && !failure && manage && readable.length"
                :nodes="readable"
                :local="data.hostName || '本机'"
              />
              <div v-if="visibleDevices.length && !failure" class="summary">
                <span data-tone="ready"
                  ><b
                    >{{ visibleDevices.filter((p) => p.online).length }} /
                    {{ visibleDevices.length }}</b
                  >
                  在线</span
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
                前往网络拓扑
              </Button>
            </Card>
            <SoftwareUpdate v-if="overview && manage && !failure" summary />
            <TaskGantt
              v-if="overview"
              :disconnected="failure"
              :devices="visibleDevices"
              :now="data.timestamp"
              @select="openDevice"
              @task="task = $event"
            />
            <template v-if="overview">
              <StudioReport
                :manage="!failure && manage === true && !data.demo"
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
                <span id="history-status" class="contents" />
              </div>
              <template v-else>
                <h1>{{ current.name }}</h1>
                <DeviceBadge :device="current" />
              </template>
              <NewJobButton
                v-if="
                  current.kind === 'photo' &&
                  !failure &&
                  manage &&
                  current.meshOnline !== false &&
                  !data.demo
                "
                :key="current.id"
                :device="current"
              />
              <span v-if="current.kind === 'generic'" class="push muted"
                >上次上报 {{ time(current.updated) }}</span
              >
            </div>
            <DeviceConnections :device="current" @connect="connectDevice" />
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
              <p v-if="!current.online" class="error" role="alert">
                {{ current.errors[0] ?? "未收到有效读数，正在等待下次上报" }}
              </p>
              <MetricList :items="current.metrics ?? []" />
            </Card>
            <Card
              as="section"
              size="panel"
              v-else-if="current.kind === 'cnc'"
              class="cnc-detail"
            >
              <div>
                <div>
                  <h3 class="row"><Radio aria-hidden="true" />设备广播</h3>
                  <p class="muted">
                    {{ current.templateName }} · 仅读取局域网状态广播。
                  </p>
                </div>
                <dl>
                  <div>
                    <dt>连接</dt>
                    <dd>{{ current.online ? "在线" : "离线" }}</dd>
                  </div>
                  <div>
                    <dt>设备上报</dt>
                    <dd>{{ current.online ? current.state : "—" }}</dd>
                  </div>
                  <div>
                    <dt>最近上报</dt>
                    <dd>{{ time(current.updated) }}</dd>
                  </div>
                </dl>
              </div>
              <CncArt />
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
                  <p v-if="!current.online" class="error">设备未连接</p>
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
    <TaskViewer
      v-if="task"
      :target="task"
      :device="taskDevice"
      :eta="taskDevice ? eta(taskDevice) : ''"
      :manage="!!manage && !failure && !!data && !data.demo"
      @queue="updateQueue"
      @close="task = undefined"
    />
  </div>
</template>
