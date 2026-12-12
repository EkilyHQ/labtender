<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  Wifi,
  WifiHigh,
  WifiLow,
  WifiZero,
  Menu,
  X,
  Settings,
  ChevronRight,
  Activity,
} from "lucide-vue-next";
import { Spool } from "lucide-vue-next";
import MetricList from "./MetricList.vue";
import { formatReading, kindIcon } from "./templates";
import Materials from "./Materials.vue";
import NodePanel from "./NodePanel.vue";
import Admin from "./Admin.vue";
import { dark } from "./theme";
import ThemePicker from "./ThemePicker.vue";
import CncArt from "./CncArt.vue";
import PhotoArt from "./PhotoArt.vue";
import PhotoTasks from "./PhotoTasks.vue";
import PrinterDetail from "./PrinterDetail.vue";
import {
  type Device,
  status,
  jobUrl,
  active,
  speed,
  issue,
  neutral,
  deviceMessages,
  time,
} from "./devices";
import JobThumbnail from "./JobThumbnail.vue";
import { LayoutDashboard, ArrowLeft } from "lucide-vue-next";
import PrinterArt from "./PrinterArt.vue";
import "./style.css";
import "./sidebar.css";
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
const failure = ref(false);
const selected = ref("");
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
    ["cnc", "CNC"],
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
      devices:
        data.value?.devices.filter((p) => deviceGroup(p) === g.kind) ?? [],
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
    category.value && category.value.kind === deviceGroup(p)
      ? category.value.path + "/" + p.id
      : p.id,
  );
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
  () => !category.value && !current.value && !settings.value && !library.value,
);
function entryStatus(p: Device) {
  if (failure.value) return "未知";
  const label = status(p);
  return p.online && p.kind === "3d" && active(p) && p.progress != null
    ? label + " " + p.progress + "%"
    : label;
}
function hint(p: Device) {
  if (failure.value) return "";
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
  return p.state !== "FAILED" && p.errors.length ? "有异常" : "";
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
          <LayoutDashboard />实验室总览
        </button>
        <button
          class="navlink"
          :class="{ chosen: library }"
          :aria-current="library ? 'page' : undefined"
          @click="show('materials')"
        >
          <Spool />耗材库
        </button>
      </nav>
      <div v-if="data && groups.length" class="device-heading">
        <span>设备</span>
        <span v-if="failure">看板已断开</span>
        <span v-else
          >{{ data.devices.filter((p) => p.online).length }} /
          {{ data.devices.length }} 在线</span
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
                :class="{
                  chosen: current?.id === p.id,
                  offline: !p.online || failure,
                }"
                :aria-current="current?.id === p.id ? 'page' : undefined"
                @click="openDevice(p)"
              >
                <b class="entry-name"
                  ><span :title="p.name">{{ p.name }}</span>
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
                <div
                  v-if="p.kind === '3d' && p.online && active(p) && !failure"
                  class="track"
                >
                  <div :style="{ width: (p.progress ?? 0) + '%' }" />
                </div>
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
          <Settings />设置
        </button>
      </div>
    </aside>
    <PrinterDetail
      v-if="data && !failure && current?.kind === '3d'"
      :device="current"
      :demo="data.demo"
      :eta="eta(current)"
      :back-label="category ? '返回' + category.label + '总览' : '返回总览'"
      @back="back"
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
      </header>
      <div class="content" :key="selected" :class="{ overview: !selected }">
        <Materials v-if="library" :offline="failure" />
        <template v-else-if="settings">
          <Admin v-if="manage" embedded />
          <section v-else-if="manage === null">正在检查管理权限…</section>
          <template v-else
            ><div class="row title">
              <h1>设置</h1>
              <span class="muted">节点只读</span>
            </div>
            <ThemePicker />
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
                ><span
                  v-if="
                    visibleDevices.some(
                      (p) => p.kind === '3d' || p.kind === 'photo',
                    )
                  "
                >
                  <b>{{
                    visibleDevices.filter(
                      (p) =>
                        p.online &&
                        (p.kind === "3d" || p.kind === "photo") &&
                        p.state === "RUNNING",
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
                :class="{
                  'printer-card': p.kind === '3d',
                  'generic-card': p.kind === 'generic',
                }"
                v-for="p in visibleDevices"
                :key="p.id"
                @click="openDevice(p)"
              >
                <div class="row top">
                  <div>
                    <span
                      class="badge"
                      :class="{ warn: issue(p), neutral: neutral(p) }"
                      :title="p.statusCode"
                      ><i />{{ status(p) }}</span
                    >
                    <h2>{{ p.name }}</h2>
                    <div class="sub" v-if="p.kind === 'generic'">
                      {{ p.templateName }} ·
                      {{
                        p.online
                          ? "上报 " + time(p.updated)
                          : "上次上报 " + time(p.updated)
                      }}
                    </div>
                    <div class="sub" v-else-if="p.kind === 'cnc'">
                      {{ p.templateName }} · 被动监听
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
                  <Activity
                    v-if="p.kind === 'generic'"
                    aria-hidden="true"
                  /><CncArt v-else-if="p.kind === 'cnc'" /><PhotoArt
                    v-else-if="p.kind === 'photo'"
                  /><JobThumbnail
                    v-else-if="p.jobId"
                    :key="p.jobId"
                    :base="jobUrl(p)"
                    :open-frame="p.openFrame"
                  /><PrinterArt v-else :open-frame="p.openFrame" />
                </div>
                <div v-if="deviceMessages(p).length" class="error">
                  {{ deviceMessages(p)[0] }}
                </div>
                <MetricList
                  v-if="p.kind === 'generic'"
                  :items="p.metrics?.slice(0, 3) ?? []"
                  compact
                />
                <template v-else-if="p.kind === 'cnc'"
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
                      ><span class="push" v-if="p.state !== 'PAUSE'">{{
                        eta(p) ? "预计 " + eta(p) + " 完成" : status(p)
                      }}</span>
                    </div>
                    <div class="track">
                      <div :style="{ width: (p.progress ?? 0) + '%' }" />
                    </div>
                  </div>
                  <div
                    v-else-if="
                      !p.online ||
                      !['FAILED', 'CANCELED', 'CANCELLED'].includes(p.state)
                    "
                    class="placeholder"
                  >
                    {{
                      !p.online
                        ? "等待重新连接"
                        : p.state === "IDLE"
                          ? "等待下一次打印"
                          : status(p)
                    }}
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
            <section v-if="current.kind === 'generic'" class="generic-detail">
              <h3 class="row"><Activity />{{ current.templateName }}</h3>
              <p class="muted">
                {{ current.categoryLabel }} · 每
                {{ current.interval }} 秒读取一次
              </p>
              <p v-if="!current.online" class="error" role="alert">
                {{ current.errors[0] ?? "未收到有效读数，正在等待下次上报" }}
              </p>
              <MetricList :items="current.metrics ?? []" />
            </section>
            <div v-else-if="current.kind === 'cnc'" class="workspace photo">
              <section>
                <CncArt />
                <h3>{{ current.templateName }}</h3>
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
              :class="{ 'tasks-only': !current.panels.length }"
            >
              <PhotoTasks
                :key="current.id"
                :device="current.id"
                :jobs="current.photoJobs"
                :online="current.online"
                :error="current.jobsError"
                :printing="current.state === 'RUNNING'"
              />
              <div v-if="current.panels.length" class="stack">
                <section v-if="current.panels.includes('queue')">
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
                <section v-if="current.panels.includes('media')">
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
          </template>
        </template>
      </div>
    </main>
  </div>
</template>
