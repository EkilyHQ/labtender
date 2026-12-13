<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch, nextTick } from "vue";
import {
  ArrowLeft,
  ChevronRight,
  Cpu,
  HardDrive,
  MemoryStick,
  MapPin,
  Network,
  ExternalLink,
  Pencil,
  Server,
  MonitorCog,
  Box,
} from "lucide-vue-next";
const props = defineProps<{ active: boolean; manage?: boolean }>();
type NodeInfo = {
  nodeId: string;
  name: string;
  locationName: string;
  studioName: string;
  role: string;
  local: boolean;
  online: boolean;
  updated: number;
  version: string;
  revision?: string;
  hardware: {
    model: string | null;
    os: string | null;
    arch: string | null;
    cores: number | null;
  };
  system: {
    uptime: number;
    cpu: number;
    temperature: number | null;
    ram: number;
    memoryUsedMB: number;
    memoryAvailableMB: number;
    memoryMB: number;
    disk: number;
    diskUsedGB: number;
    diskFreeGB: number;
    diskGB: number;
  };
  devices: {
    configured: number;
    online: number;
    offline: number;
    issues: number;
    disabled: number;
  };
  tailscale: string | null;
  network?: {
    hostname: string;
    lan: string[];
    tailscale: string[];
    dashboardUrl?: string;
  };
};
const rows = ref<NodeInfo[]>([]),
  selected = ref(""),
  detail = ref(false),
  failed = ref(false),
  loaded = ref(false),
  saving = ref(false);
const current = computed(
  () =>
    rows.value.find((item) => item.nodeId === selected.value) ?? rows.value[0],
);
const draft =
  ref<Pick<NodeInfo, "nodeId" | "revision" | "name" | "locationName">>();
const warning = ref(""),
  notice = ref("");
const back = ref<HTMLButtonElement>(),
  choices = ref<HTMLButtonElement[]>([]);
const editable = computed(
  () => props.manage && current.value?.local && current.value.revision,
);
const fmt = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});
function duration(t: number) {
  const m = Math.floor(t / 60);
  return (
    (m >= 1440 ? Math.floor(m / 1440) + " 天 " : "") +
    (m >= 60 ? (Math.floor(m / 60) % 24) + " 小时 " : "") +
    (m % 60) +
    " 分钟"
  );
}
const resources = computed(() => {
  const s = current.value.system;
  return [
    {
      label: "CPU",
      icon: Cpu,
      value: s.cpu,
      caption: s.temperature == null ? "温度未获取" : s.temperature + " °C",
    },
    {
      label: "内存",
      icon: MemoryStick,
      value: s.ram,
      caption: s.memoryUsedMB + " / " + s.memoryMB + " MiB",
      free: s.memoryAvailableMB + " MiB",
    },
    {
      label: "磁盘",
      icon: HardDrive,
      value: s.disk,
      caption: s.diskUsedGB + " / " + s.diskGB + " GiB",
      free: s.diskFreeGB + " GiB",
    },
  ];
});
const counts = computed(() => {
  const d = current.value.devices;
  return [
    ["已配置", d.configured],
    ["在线", d.online],
    ["离线", d.offline],
    ["异常", d.issues],
    ["停用", d.disabled],
  ];
});
let timer: number, controller: AbortController | undefined;
async function load() {
  if (!props.active) return;
  controller?.abort();
  const c = (controller = new AbortController());
  const timeout = window.setTimeout(() => c.abort(), 5000);
  try {
    const res = await fetch(props.manage ? "/manage/nodes" : "/api/v1/nodes", {
      cache: "no-store",
      signal: c.signal,
    });
    if (!res.ok) throw Error();
    const nodes: NodeInfo[] = await res.json();
    if (c !== controller) return;
    rows.value = nodes;
    failed.value = false;
    loaded.value = true;
  } catch {
    if (c === controller) failed.value = true;
  } finally {
    clearTimeout(timeout);
    if (c === controller) controller = undefined;
  }
}
function stop() {
  clearInterval(timer);
  const prev = controller;
  controller = undefined;
  prev?.abort();
}
watch(
  () => props.active,
  (v) => {
    stop();
    if (v) {
      load();
      timer = window.setInterval(() => {
        if (!document.hidden && !controller && !saving.value) load();
      }, 3000);
    }
  },
  { immediate: true },
);
onBeforeUnmount(stop);
async function choose(item: NodeInfo) {
  if (saving.value) return;
  selected.value = item.nodeId;
  detail.value = true;
  notice.value = "";
  await nextTick();
  back.value?.focus();
}
async function leave() {
  detail.value = false;
  await nextTick();
  choices.value
    .find((el) => el.getAttribute("aria-pressed") === "true")
    ?.focus();
}
function edit() {
  const { nodeId, revision, name, locationName } = current.value;
  draft.value = { nodeId, revision, name, locationName };
  warning.value = notice.value = "";
}
async function save() {
  if (
    saving.value ||
    !draft.value ||
    !editable.value ||
    draft.value.nodeId !== current.value.nodeId
  )
    return;
  saving.value = true;
  warning.value = "";
  try {
    const r = await fetch("/manage/node", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify(draft.value),
    });
    if (!r.ok) {
      warning.value = (await r.json()).detail || "保存失败";
      await load();
      return;
    }
    draft.value = undefined;
    notice.value = "已保存名称";
    await load();
  } catch {
    warning.value = "保存结果无法确认，请检查连接";
  } finally {
    saving.value = false;
  }
}
</script>
<template>
  <p v-if="failed" role="alert" class="error">
    节点连接中断，{{ rows.length ? "以下为上次读取结果" : "正在尝试重新连接" }}
    <button @click="load">重试</button>
  </p>
  <section class="nodes" :class="{ detail }" v-if="current">
    <div class="list">
      <h3>
        节点列表 <span>{{ rows.length }}</span>
      </h3>
      <button
        ref="choices"
        class="node-choice"
        v-for="item in rows"
        :key="item.nodeId"
        :aria-pressed="item.nodeId === current.nodeId"
        @click="choose(item)"
        :disabled="saving || (!!draft && item.nodeId !== current.nodeId)"
      >
        <span class="place"><MapPin />{{ item.locationName }}</span>
        <span class="node-name"
          ><i :class="{ down: failed || !item.online }" />{{ item.name
          }}<small v-if="item.local">本机</small></span
        >
        <ChevronRight class="arrow" />
      </button>
    </div>
    <div class="details" :key="current.nodeId">
      <button class="back" @click="leave" ref="back">
        <ArrowLeft />节点列表
      </button>
      <div class="heading">
        <div class="glyph"><Server /></div>
        <div class="identity">
          <div class="row">
            <h2>{{ current.name }}</h2>
            <span class="state" :class="{ stale: failed || !current.online }">{{
              failed ? "连接中断" : current.online ? "在线" : "离线"
            }}</span>
          </div>
          <div class="sub">
            {{ current.studioName }}　/　{{ current.locationName }}
          </div>
        </div>
        <button v-if="editable && !draft" class="edit" @click="edit">
          <Pencil />编辑名称
        </button>
        <span class="sub" v-else-if="!current.local">仅查看</span>
      </div>
      <form
        v-if="draft && draft.nodeId === current.nodeId && editable"
        @submit.prevent="save"
      >
        <label
          >地点名称<input
            v-model="draft.locationName"
            required
            maxlength="40"
            :disabled="saving"
        /></label>
        <label
          >节点名称<input
            v-model="draft.name"
            required
            maxlength="40"
            :disabled="saving"
        /></label>
        <div class="actions">
          <button type="button" :disabled="saving" @click="draft = undefined">
            取消</button
          ><button
            class="save"
            :disabled="
              saving || !draft.name.trim() || !draft.locationName.trim()
            "
          >
            {{ saving ? "保存中…" : "保存" }}
          </button>
        </div>
        <p class="error" role="alert" v-if="warning">{{ warning }}</p>
      </form>
      <p v-if="notice" role="status">{{ notice }}</p>
      <div class="metadata">
        <span>{{
          current.role === "standalone"
            ? "独立节点"
            : current.role === "primary"
              ? "主节点"
              : "普通节点"
        }}</span>
        <span>Labtender v{{ current.version }}</span
        ><span>运行 {{ duration(current.system.uptime) }}</span>
        <span>最近上报 {{ fmt.format(current.updated * 1000) }}</span>
      </div>
      <div class="resources">
        <div v-for="r in resources" :key="r.label">
          <div class="row">
            <component :is="r.icon" />{{ r.label
            }}<b class="push">{{ r.value }}%</b>
          </div>
          <div class="track"><div :style="{ width: r.value + '%' }" /></div>
          <div class="resource-info">
            {{ r.caption }}<span v-if="r.free">可用 {{ r.free }}</span>
          </div>
        </div>
      </div>
      <div class="facts">
        <div>
          <h3><MonitorCog />主机信息</h3>
          <dl>
            <dt>硬件型号</dt>
            <dd>{{ current.hardware.model || "未获取" }}</dd>
            <dt>操作系统</dt>
            <dd>{{ current.hardware.os || "未获取" }}</dd>
            <dt>处理器</dt>
            <dd>
              {{ current.hardware.arch || "未获取"
              }}{{
                current.hardware.cores
                  ? " · " + current.hardware.cores + " 核"
                  : ""
              }}
            </dd>
            <dt>节点 ID</dt>
            <dd class="id">{{ current.nodeId }}</dd>
          </dl>
        </div>
        <div>
          <h3><Network />网络连接</h3>
          <dl>
            <dt>Tailscale</dt>
            <dd>
              {{
                current.tailscale === "Running"
                  ? "已连接"
                  : current.tailscale === "Stopped"
                    ? "已停止"
                    : current.tailscale === "NeedsLogin"
                      ? "需要登录"
                      : current.tailscale || "未获取"
              }}
            </dd>
            <template v-if="manage && current.local && current.network">
              <dt>主机名</dt>
              <dd>{{ current.network.hostname }}</dd>
              <template v-if="current.network.dashboardUrl">
                <dt>看板网址</dt>
                <dd>
                  <a
                    class="dashboard-url"
                    :href="current.network.dashboardUrl"
                    target="_blank"
                    rel="noopener noreferrer"
                    title="收藏此局域网网址，节点换 IP 后仍可访问"
                  >
                    {{
                      current.network.dashboardUrl.replace(
                        /^http:\/\/|\/$/g,
                        "",
                      )
                    }}<ExternalLink />
                  </a>
                </dd>
              </template>
              <dt>局域网地址</dt>
              <dd>{{ current.network.lan.join("、") || "未获取" }}</dd>
              <dt>虚拟网地址</dt>
              <dd>{{ current.network.tailscale.join("、") || "未获取" }}</dd>
            </template>
          </dl>
        </div>
      </div>
      <div class="totals">
        <h3><Box />设备统计</h3>
        <div class="counts">
          <div v-for="[key, value] in counts" :key="key">
            {{ key }}<b>{{ value }}</b>
          </div>
        </div>
      </div>
    </div>
  </section>
  <section v-else-if="!failed" role="status">
    {{ loaded ? "暂无节点" : "正在读取节点信息…" }}
  </section>
</template>
<style scoped>
.nodes {
  padding: 0;
  display: grid;
  grid-template-columns: minmax(190px, 24%) minmax(0, 1fr);
  overflow: hidden;
  overflow-wrap: anywhere;
}
.list {
  border-right: 1px solid var(--line);
  background: var(--panel);
  padding: 20px 12px;
}
h3,
.place,
.node-name,
.edit,
.back,
.actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
h3 {
  font-weight: 620;
  font-size: 15px;
}
.list h3 {
  margin: 0 9px 15px;
}
.list h3 span,
.place,
dt,
.metadata,
.resource-info,
.counts {
  font-size: 13px;
  color: var(--sub);
  font-weight: 400;
}
.node-choice {
  width: 100%;
  border-radius: 9px;
  padding: 13px;
  position: relative;
  display: block;
  overflow-wrap: anywhere;
}
.node-choice[aria-pressed="true"] {
  background: var(--accent-soft);
  color: var(--accent);
}
.node-choice:hover {
  box-shadow: inset 0 0 0 1px var(--accent);
}
.node-name {
  font-weight: 650;
  font-size: 15px;
  margin-top: 6px;
  padding-left: 4px;
}
.place svg,
.edit svg {
  width: 15px;
}
svg {
  flex: none;
  color: var(--accent);
}
.down {
  background: var(--alert);
}
.arrow,
.back {
  display: none;
}
small {
  font-weight: 400;
  background: transparent;
  color: var(--sub);
  white-space: nowrap;
  font-size: 12px;
  padding: 0;
}
.details {
  padding: 24px 26px;
  container-type: inline-size;
  min-width: 0;
}
.heading {
  display: flex;
  align-items: center;
  gap: 12px;
}
.glyph {
  width: 44px;
  height: 44px;
  display: grid;
  place-items: center;
  background: var(--accent-soft);
  border-radius: 11px;
  flex: none;
}
.glyph svg {
  width: 24px;
  height: 24px;
}
.identity {
  flex: 1;
  min-width: 0;
}
.identity .row {
  gap: 9px;
  flex-wrap: wrap;
}
h2 {
  margin: 0;
  font-size: 21px;
}
.state {
  font-size: 12px;
  border-radius: 20px;
  font-weight: 560;
  padding: 3px 10px;
  background: var(--positive-soft);
  color: var(--positive);
}
.stale {
  background: var(--amber);
  color: var(--alert);
}
.edit,
.actions button,
.back,
.error button {
  color: var(--accent);
  font-weight: 550;
  padding: 8px 10px;
  border-radius: 7px;
}
.edit {
  border: 1px solid var(--field-line);
}
.edit:hover,
.actions button:hover {
  background: var(--accent-soft);
}
form {
  display: flex;
  align-items: end;
  gap: 12px;
  flex-wrap: wrap;
  background: var(--bg);
  padding: 14px;
  margin-top: 16px;
  border-radius: 10px;
}
label {
  display: grid;
  gap: 5px;
  flex: 1;
  min-width: 145px;
}
input {
  padding: 8px;
  width: 100%;
  min-width: 0;
}
p[role="status"] {
  color: var(--positive);
}
.metadata {
  display: flex;
  flex-wrap: wrap;
  gap: 5px 18px;
  margin: 18px 0;
}
.resources {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}
.resources > div {
  background: var(--panel);
  padding: 16px;
  border-radius: 12px;
}
.resources .row {
  gap: 7px;
}
.resources b {
  font-size: 18px;
}
.track {
  height: 5px;
  margin: 11px 0;
}
.resource-info {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 10px;
  font-size: 12px;
}
.facts {
  display: grid;
  grid-template-columns: 1.1fr 1fr;
  gap: 24px;
  padding: 24px 0;
}
dl {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 10px 16px;
  margin: 15px 0 0;
  align-items: baseline;
}
dd {
  margin: 0;
  min-width: 0;
  font-size: 13px;
}
.dashboard-url {
  color: var(--accent);
  text-decoration: none;
  overflow-wrap: anywhere;
}
.dashboard-url:hover {
  text-decoration: underline;
}
.dashboard-url svg {
  vertical-align: -2px;
  width: 13px;
  height: 13px;
  margin-left: 5px;
}
.id {
  font:
    12px ui-monospace,
    monospace;
}
.totals {
  padding-top: 20px;
  border-top: 1px solid var(--line);
}
.counts {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  margin-top: 15px;
}
.counts > div {
  text-align: center;
  border-left: 1px solid var(--line);
}
.counts > div:first-child {
  border: none;
}
.counts b {
  display: block;
  color: var(--ink);
  font-size: 19px;
}
@container (max-width:580px) {
  .facts {
    grid-template-columns: 1fr;
  }
  .resources {
    gap: 6px;
  }
  .resources > div {
    padding: 10px;
  }
  .resources .row {
    flex-wrap: wrap;
    font-size: 13px;
  }
  .resources b {
    font-size: 15px;
  }
}
@container (max-width:440px) {
  .resources {
    grid-template-columns: 1fr;
    gap: 0;
    border-block: 1px solid var(--line);
    padding: 6px 0;
  }
  .resources > div {
    border: 0;
    padding: 10px 0;
  }
  .track {
    margin: 6px 0;
  }
  .heading {
    gap: 8px;
  }
  .edit {
    font-size: 12px;
    padding: 8px 5px;
    gap: 4px;
  }
  .glyph {
    display: none;
  }
  input {
    font-size: 16px;
  }
  label {
    min-width: 100%;
  }
  .metadata {
    margin: 12px 0;
    gap: 4px 10px;
    font-size: 12px;
  }
  .counts {
    font-size: 12px;
  }
  .id {
    font-size: 11px;
  }
}
@media (max-width: 740px) {
  .nodes {
    display: block;
  }
  .nodes:not(.detail) .details,
  .detail .list {
    display: none;
  }
  .list {
    border: none;
  }
  .arrow {
    position: absolute;
    top: 30px;
    right: 7px;
    display: block;
  }
  .node-choice {
    padding-right: 30px;
  }
  .node-choice[aria-pressed="true"] {
    background: transparent;
    color: inherit;
  }
  .details {
    padding: 10px 16px 18px;
  }
  .back {
    display: flex;
    padding-left: 0;
    margin-bottom: 10px;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .node-choice,
  .edit {
    transition: background 0.18s;
  }
  .details,
  form {
    animation: reveal-panel 0.22s ease-out;
  }
}
</style>
