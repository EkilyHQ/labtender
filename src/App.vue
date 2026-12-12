<script setup lang="ts">
import { computed, ref } from "vue";
import {
  Wifi,
  WifiHigh,
  WifiLow,
  WifiZero,
  Menu,
  Settings,
  ChevronRight,
  Moon,
  Sun,
  Factory,
  Images,
  Box as Cube,
} from "lucide-vue-next";
import { Spool } from "lucide-vue-next";
import Materials from "./Materials.vue";
import NodePanel from "./NodePanel.vue";
import Admin from "./Admin.vue";
import CncArt from "./CncArt.vue";
import PhotoArt from "./PhotoArt.vue";
import PhotoTasks from "./PhotoTasks.vue";
import PrintTask from "./PrintTask.vue";
import JobThumbnail from "./JobThumbnail.vue";
import PrinterReadings, { type Readings } from "./PrinterReadings.vue";
import Camera from "./Camera.vue";
import { LayoutDashboard, ArrowLeft } from "lucide-vue-next";
import PrinterArt from "./PrinterArt.vue";
import "./style.css";
type Tray = {
  status: string;
  label: string;
  type: string | null;
  color: string | null;
  remaining: number | null;
  active: boolean;
};
type Device = {
  readings?: Readings;
  camera?: boolean | null;
  jobId?: string;
  kind?: string;
  accepting?: boolean;
  queue?: number;
  jobsError?: boolean;
  photoJobs?: { task: string; state: string; format: string }[];
  ribbon?: number;
  media?: string;
  resolution?: string;
  message?: string;
  model: string;
  id: string;
  name: string;
  state: string;
  online: boolean;
  connection: string;
  updated: number | null;
  task: string | null;
  progress: number | null;
  minutes: number | null;
  layer: number | null;
  layers: number | null;
  errors: string[];
  materials: Tray[];
  temperatures: Record<string, (number | null)[]>;
};
type Snapshot = {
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
const dark = ref(
  localStorage.theme
    ? localStorage.theme === "dark"
    : matchMedia("(prefers-color-scheme:dark)").matches,
);
function theme() {
  dark.value = !dark.value;
  localStorage.theme = dark.value ? "dark" : "light";
}
const failure = ref(false);
const selected = ref("");
const labels: Record<string, string> = {
  STOPPED: "已停止",
  IDLE: "空闲",
  RUNNING: "打印中",
  PREPARE: "准备中",
  PAUSE: "已暂停",
  FINISH: "已完成",
  FAILED: "失败",
  SLICING: "切片中",
};
const temp: Record<string, string> = {
  tool0: "喷嘴 1",
  tool1: "喷嘴 2",
  bed: "热床",
  nozzle: "喷嘴",
  chamber: "腔体",
};
const status = (p: Device) =>
  p.online
    ? p.kind === "cnc"
      ? p.state === "Idle"
        ? "空闲"
        : p.state
      : p.kind === "photo" && p.state === "IDLE"
        ? p.accepting
          ? "就绪"
          : "空闲"
        : labels[p.state] || p.state
    : p.connection === "stale"
      ? "数据过期"
      : "离线";
const jobUrl = (p: Device) =>
  "/api/v1/devices/" + encodeURIComponent(p.id) + "/job/" + p.jobId;
const active = (p: Device) =>
  ["RUNNING", "PREPARE", "PAUSE", "SLICING"].includes(p.state);
function speed(p: Device) {
  const value = p.readings?.speed;
  if (!value || !active(p)) return "";
  return [value.mode, value.percent != null ? value.percent + "%" : null]
    .filter(Boolean)
    .join(" ");
}
const issue = (p: Device) =>
  !p.online ||
  p.accepting === false ||
  p.state === "STOPPED" ||
  p.state === "PAUSE" ||
  p.errors.length ||
  p.state === "FAILED";
const time = (n: number | null) =>
  n
    ? new Date(n * 1000).toLocaleTimeString("zh-CN", { hour12: false })
    : "暂无";
const duration = (m: number | null) =>
  m == null
    ? "—"
    : (m >= 60 ? Math.floor(m / 60) + " 小时 " : "") + (m % 60) + " 分钟";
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
    if (brand.value.revision === old) brand.value = b;
  } catch {
    /* Retry with the next snapshot. */
  } finally {
    loadingBrand = false;
  }
}
let received = 0;
function update(v: Snapshot) {
  if (!data.value || v.timestamp >= data.value.timestamp) {
    data.value = v;
    syncBrand(v.brandingRevision);
    received = Date.now();
    failure.value = false;
  }
}
fetch("/api/v1/overview")
  .then((r) => r.json())
  .then(update)
  .catch(() => {
    if (!received) failure.value = true;
  });
const stream = new EventSource("/api/v1/events");
stream.onmessage = (e) => update(JSON.parse(e.data));
stream.onerror = () => {
  if (!received) failure.value = true;
};
setInterval(() => {
  if (Date.now() - received > 12000) {
    failure.value = true;
  }
}, 2000);
const trayText: Record<string, string> = {
  empty: "空槽",
  unknown: "未识别",
  reading: "读取中",
  loaded: "已装料",
};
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
const library = computed(() => selected.value === "materials");
const settings = computed(() => selected.value === "settings");
async function permissions() {
  try {
    const r = await fetch("/api/v1/access", { cache: "no-store" });
    manage.value = r.ok && (await r.json()).manage === true;
  } catch {
    manage.value = false;
  }
}
permissions();
window.addEventListener("pageshow", (e) => {
  if (e.persisted) permissions();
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
function show(id = "") {
  closeNav();
  location.hash = id ? id.split("/").map(encodeURIComponent).join("/") : "";
  selected.value = id;
  window.scrollTo(0, 0);
}
function restore() {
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
    !document.querySelector("dialog[open]") &&
    !(mobile.value && sidebar.value?.matches(":popover-open")) &&
    selected.value
  )
    back();
});
const media = (p: Device) =>
  p.media === "na_index-4x6_4x6in" ? "4 × 6 英寸" : p.media || "未知";
const ribbon = (p: Device) => (p.ribbon == null ? "未知" : p.ribbon + "%");
const temps = (d: Device) =>
  Object.entries(d.temperatures).filter(
    ([k]) =>
      k !== "nozzle" ||
      !("tool0" in d.temperatures && "tool1" in d.temperatures),
  );
function wifiIcon(dbm: number) {
  return dbm >= -55
    ? Wifi
    : dbm >= -67
      ? WifiHigh
      : dbm >= -77
        ? WifiLow
        : WifiZero;
}
function nozzleSpec(device: Device, key: string) {
  if (!device.online || !["nozzle", "tool0", "tool1"].includes(key)) return "";
  const nozzle = device.readings?.nozzles.find((n) =>
    n.index === null ? key === "nozzle" : key === "tool" + n.index,
  );
  if (!nozzle) return "";
  return [
    nozzle.material,
    nozzle.diameter != null ? nozzle.diameter + " mm" : null,
  ]
    .filter(Boolean)
    .join(" ");
}
const temperatureRows = computed(() => {
  const device = current.value;
  if (device?.kind !== "3d") return [];
  const order = ["tool0", "tool1", "nozzle", "bed", "chamber"];
  return temps(device)
    .map(([key, pair]) => ({ key, pair, spec: nozzleSpec(device, key) }))
    .sort((a, b) => order.indexOf(a.key) - order.indexOf(b.key));
});
const categories = [
  { kind: "3d", label: "3D 打印机", icon: Cube },
  { kind: "photo", label: "照片打印机", icon: Images },
  { kind: "cnc", label: "CNC", icon: Factory },
].map((g) => ({ ...g, path: "type/" + g.kind }));
const category = computed(() =>
  categories.find(
    (g) => selected.value === g.path || selected.value.startsWith(g.path + "/"),
  ),
);
const groups = computed(() =>
  categories
    .map((g) => ({
      ...g,
      devices: data.value?.devices.filter((p) => p.kind === g.kind) ?? [],
    }))
    .filter((g) => g.devices.length),
);
const visibleDevices = computed(() =>
  category.value
    ? (groups.value.find((g) => g.kind === category.value?.kind)?.devices ?? [])
    : (data.value?.devices ?? []),
);
const current = computed(() =>
  visibleDevices.value.find(
    (p) =>
      selected.value ===
      (category.value ? category.value.path + "/" + p.id : p.id),
  ),
);
function openDevice(p: Device) {
  show(
    category.value && category.value.kind === p.kind
      ? category.value.path + "/" + p.id
      : p.id,
  );
}
const folded = ref<Record<string, boolean>>({});
for (const { kind } of categories) {
  try {
    folded.value[kind] = localStorage.getItem("labtender.fold." + kind) === "1";
  } catch {}
}
function toggleGroup(kind: string) {
  folded.value[kind] = !folded.value[kind];
  try {
    localStorage.setItem(
      "labtender.fold." + kind,
      folded.value[kind] ? "1" : "0",
    );
  } catch {}
}
function hint(p: Device) {
  if (failure.value) return "看板已断开";
  if (!p.online) return "上次上报 " + time(p.updated);
  if (p.kind === "cnc") return "上报 " + time(p.updated);
  if (p.kind === "photo")
    return "队列 " + (p.queue ?? "—") + " · 色带 " + ribbon(p);
  if (p.state === "RUNNING")
    return (p.progress ?? "—") + "%" + (eta(p) ? " · " + eta(p) + " 完成" : "");
  return p.errors.length ? "有异常" : p.state === "FINISH" ? "任务已结束" : "";
}
</script>
<template>
  <div class="shell" :class="{ dark }">
    <aside id="navigation" ref="sidebar" :popover="mobile ? 'auto' : undefined">
      <div class="brand">
        <img
          :src="brand.logo || '/mark.svg'"
          width="32"
          height="32"
          alt=""
        /><span :title="brand.name">{{ brand.name }}</span>
      </div>
      <button
        class="navlink"
        :class="{ chosen: !category && !current && !settings && !library }"
        @click="show()"
      >
        <LayoutDashboard />实验室总览
      </button>
      <button
        class="navlink"
        :class="{ chosen: library }"
        @click="show('materials')"
      >
        <Spool />耗材库
      </button>
      <button
        class="navlink"
        :class="{ chosen: settings }"
        @click="show('settings')"
      >
        <Settings />设置
      </button>
      <div class="device-nav">
        <div class="group" v-for="group in groups" :key="group.label">
          <div
            class="type-row"
            :class="{ chosen: category?.kind === group.kind && !current }"
          >
            <button
              class="row type-link"
              :aria-label="group.label + '总览'"
              :aria-current="
                category?.kind === group.kind && !current ? 'page' : undefined
              "
              @click="show(group.path)"
            >
              <component :is="group.icon" />{{ group.label
              }}<span class="push">{{ group.devices.length }}</span>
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
                :class="{ chosen: current?.id === p.id }"
                @click="openDevice(p)"
              >
                <b class="entry-name"
                  ><span>{{ p.name }}</span>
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
                <div class="row">
                  <i :class="{ attention: issue(p) || failure }" />{{
                    failure ? "未知" : status(p)
                  }}<span class="push">{{ hint(p) }}</span>
                </div>
                <div
                  v-if="p.kind === '3d' && active(p) && !failure"
                  class="track"
                >
                  <div :style="{ width: (p.progress ?? 0) + '%' }" />
                </div>
              </button>
            </div>
          </div>
        </div>
      </div>
    </aside>
    <main>
      <header class="row">
        <button class="mobile" aria-label="设备导航" popovertarget="navigation">
          <Menu /><img
            :src="brand.logo || '/mark.svg'"
            width="24"
            height="24"
            alt=""
          /><span>{{ brand.name }}</span></button
        ><span class="crumb"
          >实验室　 /　
          {{
            library
              ? "耗材库"
              : settings
                ? "设置"
                : (current?.name ?? category?.label ?? "总览")
          }}</span
        ><small v-if="data?.demo">模拟数据</small>
        <span v-if="data && !failure" class="live push"
          ><i />实时更新 · {{ time(data.timestamp) }}</span
        ><button
          class="icon mobile-settings"
          :aria-label="library ? '返回总览' : '耗材库'"
          @click="show(library ? '' : 'materials')"
        >
          <ArrowLeft v-if="library" /><Spool v-else /></button
        ><button
          class="icon mobile-settings"
          :aria-label="settings ? '返回总览' : '设置'"
          @click="show(settings ? '' : 'settings')"
        >
          <ArrowLeft v-if="settings" /><Settings v-else />
        </button>
        <button class="icon" aria-label="切换主题" @click="theme">
          <Sun v-if="dark" /><Moon v-else />
        </button>
      </header>
      <div class="content" :key="selected" :class="{ overview: !selected }">
        <Materials v-if="library" :offline="failure" />
        <template v-else-if="settings">
          <Admin v-if="manage" embedded />
          <section v-else-if="manage === null">正在检查管理权限…</section>
          <template v-else
            ><div class="row title">
              <h1>节点管理</h1>
              <span class="muted">只读</span>
            </div>
            <NodePanel active
          /></template>
        </template>
        <section v-else-if="failure" role="alert">
          看板连接中断，正在尝试重新连接…
        </section>
        <section v-else-if="!data">正在获取设备状态…</section>
        <template v-else>
          <template v-if="!current">
            <div class="row title">
              <button
                v-if="category"
                class="icon"
                aria-label="返回总览"
                @click="show()"
              >
                <ArrowLeft />
              </button>
              <h1>{{ category ? category.label + "总览" : "实验室总览" }}</h1>
              <div class="summary">
                <span
                  ><b
                    >{{ visibleDevices.filter((p) => p.online).length }} /
                    {{ visibleDevices.length }}</b
                  >
                  在线</span
                ><span v-if="category?.kind !== 'cnc'">
                  <b>{{
                    visibleDevices.filter(
                      (p) =>
                        p.online && p.kind !== "cnc" && p.state === "RUNNING",
                    ).length
                  }}</b>
                  打印中</span
                ><span :class="{ attention: visibleDevices.some(issue) }"
                  ><b>{{ visibleDevices.filter(issue).length }}</b> 需关注</span
                >
              </div>
            </div>
            <section v-if="!visibleDevices.length">
              {{ category ? "该类型暂无设备" : "还没有配置设备" }}
            </section>
            <div class="grid">
              <button
                class="device"
                v-for="p in visibleDevices"
                :key="p.id"
                @click="openDevice(p)"
              >
                <div class="row top">
                  <div>
                    <span class="badge" :class="{ warn: issue(p) }"
                      ><i />{{ status(p) }}</span
                    >
                    <h2>{{ p.name }}</h2>
                    <div class="sub" v-if="p.kind === 'cnc'">
                      Makera CNC · 被动监听
                    </div>
                    <div class="sub" v-else-if="p.kind === 'photo'">
                      {{
                        p.online
                          ? "照片打印机 · " + (p.message || status(p))
                          : "上次上报 " + time(p.updated)
                      }}
                    </div>
                    <div v-else class="sub">
                      {{
                        !p.online
                          ? "上次上报 " + time(p.updated)
                          : p.state === "IDLE"
                            ? "暂无打印任务"
                            : p.task || "任务名未知"
                      }}
                    </div>
                  </div>
                  <CncArt v-if="p.kind === 'cnc'" /><PhotoArt
                    v-else-if="p.kind === 'photo'"
                  /><JobThumbnail
                    v-else-if="p.jobId"
                    :key="p.jobId"
                    :base="jobUrl(p)"
                    :model="p.model"
                  /><PrinterArt v-else :openFrame="p.model === 'A1'" />
                </div>
                <div v-if="p.errors.length" class="error">
                  {{ p.errors[0] }}
                </div>
                <template v-if="p.kind === 'cnc'"
                  ><div class="placeholder">
                    {{ p.online ? "正在接收广播" : "未收到近期广播" }}
                  </div>
                  <div class="temps">
                    <div>
                      设备上报<strong>{{ p.online ? p.state : "—" }}</strong>
                    </div>
                    <div>
                      最近上报<strong>{{ time(p.updated) }}</strong>
                    </div>
                  </div>
                  <div class="row foot">
                    UDP<span class="push">查看详情</span><ChevronRight /></div
                ></template>
                <template v-else-if="p.kind === 'photo'"
                  ><div class="placeholder">
                    {{
                      p.accepting == null
                        ? "等待上报"
                        : p.accepting
                          ? "可接收任务"
                          : "暂停接收任务"
                    }}
                  </div>
                  <div class="temps">
                    <div>
                      队列<strong>{{ p.queue ?? "—" }}</strong>
                    </div>
                    <div>
                      相纸<strong>{{ media(p) }}</strong>
                    </div>
                    <div>
                      色带上报<strong>{{ ribbon(p) }}</strong>
                    </div>
                  </div>
                  <div class="row foot">
                    {{ p.resolution }}<span class="push">查看详情</span
                    ><ChevronRight /></div
                ></template>
                <template v-else
                  ><div
                    class="progress"
                    v-if="active(p) || p.state === 'FINISH'"
                  >
                    <div class="row">
                      <b>{{ p.progress ?? "—" }}%</b
                      ><span
                        class="speed-mode"
                        v-if="speed(p)"
                        title="打印速度模式与倍率"
                        >{{ speed(p) }}</span
                      ><span
                        >{{ p.layer ?? "—" }} / {{ p.layers ?? "—" }} 层</span
                      ><span class="push">{{
                        eta(p) ? "预计 " + eta(p) + " 完成" : status(p)
                      }}</span>
                    </div>
                    <div class="track">
                      <div :style="{ width: (p.progress ?? 0) + '%' }" />
                    </div>
                  </div>
                  <div v-else class="placeholder">
                    {{
                      !p.online
                        ? "等待重新连接"
                        : p.state === "IDLE"
                          ? "等待下一次打印"
                          : status(p)
                    }}
                  </div>
                  <div class="temps">
                    <div v-for="[key, pair] in temps(p)" :key="key">
                      {{ temp[key]
                      }}<strong
                        >{{ pair[0] ?? "—" }}°
                        <em v-if="pair[1] != null">/ {{ pair[1] }}°</em></strong
                      >
                    </div>
                    <span v-if="!temps(p).length">暂无温度数据</span>
                  </div>
                  <div class="row foot">
                    <div class="swatches">
                      <i
                        v-for="t in p.materials"
                        :key="t.label"
                        :class="{ used: t.active, empty: !t.color }"
                        :title="t.label + ' ' + (t.type ?? trayText[t.status])"
                        :style="{
                          backgroundColor: t.color ? '#' + t.color : undefined,
                        }"
                      />
                    </div>
                    <span class="push">查看现场</span><ChevronRight />
                  </div>
                </template>
              </button>
            </div>
          </template>
          <template v-else>
            <div class="row title">
              <button
                class="icon"
                :aria-label="
                  category ? '返回' + category.label + '总览' : '返回总览'
                "
                @click="back()"
              >
                <ArrowLeft />
              </button>
              <h1>{{ current.name }}</h1>
              <span class="badge" :class="{ warn: issue(current) }"
                ><i />{{ status(current) }}</span
              ><span class="push muted"
                >上次上报 {{ time(current.updated) }}</span
              >
            </div>
            <div v-if="current.kind === 'cnc'" class="workspace photo">
              <section>
                <CncArt />
                <h3>Makera CNC</h3>
              </section>
              <section>
                <h3>设备广播</h3>
                <div class="tray">
                  连接<b class="push">{{ current.online ? "在线" : "离线" }}</b>
                </div>
                <div class="tray">
                  设备上报<b class="push">{{
                    current.online ? current.state : "—"
                  }}</b>
                </div>
                <div class="tray">
                  最近上报<b class="push">{{ time(current.updated) }}</b>
                </div>
                <p class="muted">仅读取局域网状态广播。</p>
              </section>
            </div>
            <div
              v-else-if="current.kind === 'photo'"
              class="workspace printer-workspace"
            >
              <PhotoTasks
                :key="current.id"
                :device="current.id"
                :jobs="current.photoJobs"
                :online="current.online"
                :error="current.jobsError"
                :printing="current.state === 'RUNNING'"
              />
              <div class="stack">
                <section>
                  <h3>打印队列</h3>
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
                </section>
                <section>
                  <h3>介质与耗材</h3>
                  <div class="tray">
                    相纸规格<b class="push">{{ media(current) }}</b>
                  </div>
                  <div class="tray">
                    默认分辨率<b class="push">{{
                      current.resolution || "未知"
                    }}</b>
                  </div>
                  <div class="tray">
                    色带 · 设备上报<b class="push">{{ ribbon(current) }}</b>
                  </div>
                </section>
              </div>
            </div>
            <div v-else class="workspace printer-workspace">
              <div class="stack">
                <Camera
                  :key="current.id"
                  :id="current.id"
                  :model="current.model"
                  :online="current.online"
                  :demo="data.demo"
                  :lights="current.readings?.lights"
                  :resolution="current.readings?.resolution"
                />
                <PrintTask
                  :key="current.id"
                  :device="current.id"
                  :active="active(current)"
                  :base="current.jobId ? jobUrl(current) : undefined"
                  :layer="current.layer"
                >
                  <span class="task-name">
                    {{
                      current.state === "IDLE"
                        ? "暂无打印任务"
                        : current.task || "暂无任务信息"
                    }}
                  </span>
                  <template v-if="active(current) || current.state === 'FINISH'"
                    ><div class="task-progress">
                      <div class="row">
                        <b>{{ current.progress ?? "—" }}%</b
                        ><span
                          class="speed-mode"
                          v-if="speed(current)"
                          title="打印速度模式与倍率"
                          >{{ speed(current) }}</span
                        ><span class="push"
                          >第 {{ current.layer ?? "—" }} /
                          {{ current.layers ?? "—" }} 层</span
                        >
                      </div>
                      <div class="track">
                        <div
                          :style="{ width: (current.progress ?? 0) + '%' }"
                        />
                      </div>
                    </div>
                    <div v-if="active(current)" class="task-time">
                      剩余 {{ duration(current.minutes)
                      }}<b>{{
                        eta(current)
                          ? "预计 " + eta(current) + " 完成"
                          : status(current)
                      }}</b>
                    </div></template
                  >
                  <template #issues
                    ><p v-for="err in current.errors" :key="err" class="error">
                      {{ err }}
                    </p>
                    <p v-if="!current.online" class="error">
                      {{
                        current.connection === "offline"
                          ? "设备连接已断开"
                          : "等待新鲜遥测"
                      }}
                    </p>
                  </template></PrintTask
                >
              </div>
              <div class="stack">
                <section class="temperature-card" aria-label="当前 / 目标温度">
                  <div class="temps">
                    <div
                      v-for="{ key, pair, spec } in temperatureRows"
                      :key="key"
                    >
                      <div class="temp-label">
                        {{ temp[key] }}<span v-if="spec">{{ spec }}</span>
                      </div>
                      <strong title="当前 / 目标温度"
                        >{{ pair[0] ?? "—" }}°
                        <em>/ {{ pair[1] ?? "—" }}°</em></strong
                      >
                    </div>
                    <span v-if="!temperatureRows.length">暂无温度信息</span>
                  </div>
                  <PrinterReadings
                    v-if="current.online && current.readings"
                    :key="'readings-' + current.id"
                    :info="current.readings"
                    :camera="current.camera"
                    :status="status(current)"
                  />
                </section>
                <section>
                  <h3>耗材与槽位</h3>
                  <p class="muted" v-if="current.model === 'A1'">
                    此设备不支持余量读取
                  </p>
                  <p v-if="!current.materials.length">暂无槽位信息</p>
                  <div
                    class="tray"
                    v-for="t in current.materials"
                    :key="t.label"
                  >
                    <i
                      :class="{ used: t.active, empty: !t.color }"
                      :style="{
                        backgroundColor: t.color ? '#' + t.color : undefined,
                      }"
                    />
                    <div>
                      <b>{{ t.type || trayText[t.status] }}</b><small
                        v-if="t.active"
                        >使用中</small
                      >
                      <div class="muted">
                        {{ t.label
                        }}{{
                          current.model === "X2D" && t.label.startsWith("外置")
                            ? " · 手动配置"
                            : ""
                        }}
                      </div>
                    </div>
                    <em v-if="current.model !== 'A1'" class="push">{{
                      t.status === "empty"
                        ? "—"
                        : t.remaining == null
                          ? "余量未知"
                          : "约 " + t.remaining + "%"
                    }}</em>
                  </div>
                </section>
              </div>
            </div>
          </template>
        </template>
      </div>
    </main>
  </div>
</template>
