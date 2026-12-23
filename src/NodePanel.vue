<script setup lang="ts">
import { retiredDevice } from "./templates";
import StudioHealth from "./StudioHealth.vue";
import SyncBadge from "./SyncBadge.vue";
import { Progress } from "@/components/ui/progress";
import { NativeSelect } from "@/components/ui/native-select";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { readModel, syncText } from "./viewCache";
import ReplicaStatus from "./ReplicaStatus.vue";
import RemoteHost from "./RemoteHost.vue";
import SoftwareUpdate from "./SoftwareUpdate.vue";
import { computed, onBeforeUnmount, ref, watch } from "vue";
import {
  ChevronRight,
  Cpu,
  HardDrive,
  MemoryStick,
  Network,
  ExternalLink,
  Pencil,
  MonitorCog,
  Box,
} from "@lucide/vue";
import NetworkMap from "./NetworkMap.vue";
import HostPlugins from "./HostPlugins.vue";
import MeshPanel from "./MeshPanel.vue";
import OptionSheet from "./OptionSheet.vue";
import NetworkIcon from "./NetworkIcon.vue";
import { scopedId } from "./mesh";
import { active, status, type Device } from "./devices";
import {
  deviceStatus,
  groups,
  available,
  type Observation,
  peerStatus,
  transportName,
  type Host,
  type NodeInfo,
  type SharedHost,
  type MappedDevice,
} from "./topology";
const props = defineProps<{
  active: boolean;
  manage?: boolean;
  devices?: MappedDevice[];
  readings?: Device[];
  windows?: boolean;
  embedded?: boolean;
}>();
const emit = defineEmits<{ edit: [id: string]; inspect: [id: string] }>();

const rows = ref<NodeInfo[]>([]),
  selected = ref(""),
  failed = ref(false),
  loaded = ref(false),
  saving = ref(false);
const local = computed(() => rows.value.find((n) => n.local));
const direct = computed(() => local.value?.sharing);
const ready = computed(() =>
  direct.value
    ? direct.value.ready && !direct.value.mismatch
    : local.value?.tailscale === "Running",
);
const systems = { mac: "macOS", win: "Windows", linux: "Linux" };
const shapes = {
  laptop: "笔记本",
  desktop: "台式机",
  pi: "树莓派",
  server: "服务器",
};
function iconTitle(value: string) {
  const [shape, system] = value.split(":");
  return [
    shapes[shape as keyof typeof shapes] || "外形待选",
    systems[system as keyof typeof systems] || "系统待选",
  ].join(" · ");
}
const iconRevision = ref(0);
function preference(id: string, field: string) {
  void iconRevision.value;
  try {
    return localStorage.getItem("labtender:icon:" + id + ":" + field) || "";
  } catch {
    return "";
  }
}
const iconError = ref(false);
function selectIcon(id: string, field: string, event: Event) {
  const key = "labtender:icon:" + id + ":" + field;
  const value = (event.target as HTMLSelectElement).value;
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
    iconError.value = false;
  } catch {
    iconError.value = true;
  }
  iconRevision.value++;
}
function lastHost(peer: SharedHost, mismatch = direct.value?.mismatch) {
  if (peer.changed || mismatch) return;
  const source = peer.detail || peer.lastHost;
  if (source?.nodeId !== peer.node || !source.hardware) return;
  const { model, os, arch, cores } = source.hardware;
  return {
    nodeId: peer.node,
    name: source.name,
    locationName: source.locationName,
    hardware: { model, os, arch, cores },
  };
}
function platform(
  id: string,
  n?: Partial<Pick<NodeInfo, "hardware" | "local">>,
) {
  const model = n?.hardware?.model || "";
  const os = n?.hardware?.os || "";
  const pi = /raspberry pi/i.test(model);
  const system =
    preference(id, "system") ||
    (/macos|darwin/i.test(os)
      ? "mac"
      : /windows/i.test(os) || (n?.local && props.windows)
        ? "win"
        : pi ||
            /linux|ubuntu|debian|fedora|raspberry pi os|centos|suse|alpine|red hat/i.test(
              os,
            )
          ? "linux"
          : "unknown");
  const shape =
    preference(id, "shape") ||
    (pi
      ? "pi"
      : /macbook|^Mac17,9$|thinkpad|laptop|notebook|latitude|elitebook|ideapad/i.test(
            model,
          )
        ? "laptop"
        : /imac|macmini|macpro|macstudio|desktop|optiplex|thinkcentre/i.test(
              model,
            )
          ? "desktop"
          : /server|poweredge|proliant/i.test(model)
            ? "server"
            : "unknown");
  return shape + ":" + system;
}
const hosts = computed<Host[]>(() => {
  const ordered = [...rows.value].sort(
    (a, b) => Number(b.local) - Number(a.local),
  );
  const result: Host[] = ordered.map((n) => ({
    id: n.nodeId,
    name: n.name,
    local: n.local,
    slicer: n.plugins?.some(
      (p) => p.capability === "slice" && p.enabled && p.available,
    ),
    online: n.online,
    platform: platform(n.nodeId, n),
    location: n.locationName,
    address: n.network?.lan[0],
    hostname: n.network?.hostname,
    state: n.online ? "在线" : "离线",
    devices: n.local ? (props.devices ?? []) : [],
  }));
  for (const peer of direct.value?.peers ?? []) {
    if (
      !/^[0-9a-f]{32}$/.test(peer.node) ||
      result.some((h) => h.id === peer.node)
    )
      continue;
    const connected = ready.value && peer.connected && !peer.changed;
    const detail =
      !peer.changed &&
      !direct.value?.mismatch &&
      peer.detail?.nodeId === peer.node
        ? peer.detail
        : undefined;
    const display = detail || lastHost(peer);
    const parent =
      peer.via &&
      direct.value?.peers.find((h) => h.node === peer.via && !h.changed);
    // Hosts are ordered by increasing distance. Never draw an unknown
    // parent as a direct connection to this computer.
    if (peer.via && !parent) continue;
    result.push({
      observed: peer.devices !== undefined,
      automatic: peer.automatic,
      via: peer.via,
      path: peer.path,
      id: peer.node,
      name: peer.name,
      local: false,
      platform: platform(peer.node, display),
      tailHint:
        connected && peer.transport === "lan"
          ? detail?.tailscale === "Surge"
            ? "已检测到 Surge"
            : detail?.tailscale === "Running"
              ? "Tailscale 已连接"
              : undefined
          : undefined,
      online: connected,
      location: display?.locationName || "共享主机",
      transport: peer.transport,
      slicer:
        connected &&
        (peer.slicer ||
          peer.capabilities?.some((p) => p.capability === "slice")),
      state:
        connected && peer.transport
          ? peer.automatic
            ? "自动直连 · " + transportName(peer.transport)
            : parent
              ? "经 " + parent.name
              : transportName(peer.transport) +
                (peer.syncAge == null ? "" : " · " + peer.syncAge + " 秒前")
          : peer.syncAge != null && peer.syncAge < 180
            ? "正在重连"
            : peerStatus(peer, !!direct.value?.mismatch, ready.value),
      devices:
        peer.changed || direct.value?.mismatch
          ? []
          : (peer.devices ?? []).map((d) => ({
              ...d,
              online: connected && d.online,
            })),
    });
  }
  return result;
});
const tailAccess = computed(() => {
  const s = direct.value;
  if (s?.tailscaleProxy === "Surge") return "Surge";
  if (s?.tailscale ?? local.value?.tailscale === "Running") return "native";
});
const host = computed(() => hosts.value.find((h) => h.id === selected.value));
const routeHosts = computed(() =>
  (host.value?.path ?? []).flatMap((id) =>
    hosts.value.filter((h) => h.id === id),
  ),
);
const deviceId = ref("");
const leaf = computed(() =>
  host.value?.devices.find((d) => d.id === deviceId.value),
);
const remote = computed(() =>
  direct.value?.peers.find((p) => p.node === host.value?.id),
);
const identityChanged = computed(
  () => remote.value?.changed || direct.value?.mismatch,
);
const lastHardware = computed(() => {
  if (!remote.value || host.value?.online) return;
  const hardware = lastHost(remote.value)?.hardware;
  return [hardware?.model, hardware?.os].filter(Boolean).join(" · ");
});
const current = computed<NodeInfo | undefined>(() => {
  const row = rows.value.find((n) => n.nodeId === selected.value);
  if (row) return row;
  const peer = remote.value;
  if (
    !peer?.detail ||
    identityChanged.value ||
    peer.detail.nodeId !== selected.value
  )
    return;
  return { ...peer.detail, local: false, online: !!host.value?.online };
});
const updateState = computed(() => {
  const s = current.value?.software;
  if (!s) return "";
  if (!s.supported) return "未启用更新服务";
  if (s.phase === "checking") return "检查中";
  if (s.phase === "waiting") return "等待更新";
  if (s.phase === "preparing") return "准备更新";
  if (s.phase === "switching") return "正在切换版本";
  if (s.failed) return "检查或更新未完成";
  if (s.latest) return "可更新至 v" + s.latest;
  return s.checked ? "已是最新版本" : "尚未检查";
});
const draft =
  ref<Pick<NodeInfo, "nodeId" | "revision" | "name" | "locationName">>();
const warning = ref(""),
  notice = ref("");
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
  const s = current.value?.system;
  if (!s) return [];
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
  const d = current.value?.devices;
  if (!d) return [];
  return [
    ["已配置", d.configured],
    ["在线", d.online],
    ["离线", d.offline],
    ["异常", d.issues ?? "—"],
    ["停用", d.disabled],
  ];
});
const snapshotAt = ref(0);
let timer: number, controller: AbortController | undefined;
function supportedNodes(nodes: NodeInfo[]) {
  for (const node of nodes) {
    for (const peer of node.sharing?.peers ?? []) {
      if (!peer.devices) continue;
      const visible = peer.devices.filter((d) => !retiredDevice(d));
      if (visible.length === peer.devices.length) continue;
      peer.devices = visible;
      const counts = peer.detail?.devices;
      if (counts) {
        const online = counts.online;
        counts.online = visible.filter((d) => d.online).length;
        counts.offline = visible.length - counts.online;
        counts.configured = visible.length + counts.disabled;
        // Older maps lack per-device alarms. An aggregate from a mixed
        // inventory cannot tell us which remaining printer needs attention.
        if (!counts.online) counts.issues = 0;
        else if (online > counts.online && counts.issues)
          counts.issues = counts.issues === online ? counts.online : null;
      }
    }
  }
  return nodes;
}
async function load() {
  if (!props.active) return;
  controller?.abort();
  const c = (controller = new AbortController());
  const timeout = window.setTimeout(() => c.abort(), 5000);
  const url = props.manage ? "/manage/nodes" : "/api/v1/nodes";
  const model = readModel(url);
  if (!rows.value.length) {
    const saved = model.previous();
    if (saved) {
      rows.value = supportedNodes(saved.data);
      snapshotAt.value = saved.at;
    }
  }
  try {
    const res = await fetch(url, {
      cache: "no-store",
      signal: c.signal,
    });
    if (c !== controller) return;
    if ([401, 403].includes(res.status)) {
      rows.value = [];
      snapshotAt.value = 0;
      model.forget();
    }
    if (!res.ok) throw Error();
    const nodes: NodeInfo[] = supportedNodes(await res.json());
    if (c !== controller) return;
    if (!model.current() || !Array.isArray(nodes)) throw Error();
    // Preserve just the topology projection, never settings, credentials,
    // permissions, peer keys, operation receipts or edit revisions.
    model.remember(
      nodes.map((n) => ({
        nodeId: n.nodeId,
        local: n.local,
        name: n.name,
        locationName: n.locationName,
        online: false,
        version: n.local ? n.version : undefined,
        hardware: {
          model: n.hardware?.model,
          os: n.hardware?.os,
          arch: n.local ? n.hardware?.arch : undefined,
        },
        sharing: n.sharing && {
          ready: false,
          peers: n.sharing.peers.map((p) => ({
            node: p.node,
            name: p.name,
            lastHost: lastHost(p, !!n.sharing?.mismatch),

            automatic: p.automatic,
            via: p.via,
            path: p.path,
            connected: false,
            online: false,
            devices: p.devices?.map((d) => ({
              id: d.id,
              name: d.name,
              kind: d.kind,
              alsoLocal: d.alsoLocal,
              sameAs: d.sameAs,
              online: false,
            })),
          })),
        },
      })),
    );
    snapshotAt.value = 0;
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
function choose(id: string) {
  if (saving.value || snapshotAt.value) return;
  draft.value = undefined;
  deviceId.value = "";
  selected.value = id;
  notice.value = warning.value = "";
}
function openLocal() {
  if (local.value) choose(local.value.nodeId);
}
defineExpose({
  openLocal,
  localHost: local,
  usingSnapshot: computed(() => failed.value || !!snapshotAt.value),
  localName: computed(() => local.value?.name),
  hasSharedDevices: computed(() =>
    hosts.value.some((h) => !h.local && h.devices.length > 0),
  ),
});
function deviceActivity(owner: Host, d: MappedDevice) {
  // Use the dashboard's existing telemetry. Never match two hosts by printer name.
  if (owner.online && d.enabled !== false && d.online) {
    const id = owner.local ? d.id : scopedId(owner.id, d.id);
    const live = props.readings?.find((row) => row.id === id);
    if (live?.online && live.state) {
      return active(live) && live.progress != null
        ? status(live) + " · " + live.progress + "%"
        : status(live);
    }
  }
  return deviceStatus(d, owner.online);
}
function observations(owner: string, id: string) {
  return (
    [...groups(hosts.value).values()].find((rows) =>
      rows.some((o) => o.host.id === owner && o.device.id === id),
    ) ?? []
  );
}
const routes = computed(() =>
  observations(host.value?.id ?? "", deviceId.value),
);
function target(o: Observation) {
  return o.host.local ? o.device.id : scopedId(o.host.id, o.device.id);
}
function follow(o: Observation) {
  if (
    failed.value ||
    snapshotAt.value ||
    !routes.value.includes(o) ||
    !available(o)
  )
    return;
  emit("inspect", target(o));
}
function openDevice(owner: string, d: MappedDevice) {
  if (snapshotAt.value) return;
  if (
    observations(owner, d.id).length < 2 &&
    props.manage &&
    !d.displayOnly &&
    local.value?.nodeId === owner
  ) {
    emit("edit", d.id);
    return;
  }
  choose(owner);
  deviceId.value = d.id;
}
function inspect() {
  const h = host.value,
    d = leaf.value;
  if (!h || !d) return;
  if (failed.value || !h.online) return;
  if (h.local) emit("inspect", d.id);
  else if (remote.value?.connected && /^[a-zA-Z0-9_-]{1,96}$/.test(d.id))
    emit("inspect", scopedId(h.id, d.id));
}
watch(host, (h) => {
  if (!h && selected.value) choose("");
});
function edit() {
  if (!current.value) return;
  const { nodeId, revision, name, locationName } = current.value;
  draft.value = { nodeId, revision, name, locationName };
  warning.value = notice.value = "";
}
async function save() {
  if (
    saving.value ||
    !draft.value ||
    !editable.value ||
    draft.value.nodeId !== current.value?.nodeId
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
  <p v-if="failed && !host" role="alert" class="error">
    节点连接中断，{{ rows.length ? "以下为上次读取结果" : "正在尝试重新连接" }}
    <Button variant="link" size="inline" @click="load">重试</Button>
  </p>
  <NetworkMap
    v-if="hosts.length"
    :manage="manage"
    :hosts="hosts"
    :edges="direct?.edges"
    :tail-access="tailAccess"
    :stale="failed || !!snapshotAt"
    @host="choose"
    @device="openDevice"
    @sharing="openLocal"
  >
    <SyncBadge scope="拓扑" :note="snapshotAt && !failed ? syncText({ oldest: snapshotAt, refreshing: 1 }) : ''" />
    <template #health="{ compute }">
      <StudioHealth
        v-if="manage"
        :hosts="hosts"
        :local="local"
        :readings="readings"
        :stale="failed || !!snapshotAt"
        @host="choose"
        @compute="compute"
      />
    </template>
  </NetworkMap>
  <Card
    as="section"
    size="panel"
    v-else-if="(failed || loaded) && devices?.length"
    class="fallback"
    aria-label="本机设备"
  >
    <h3><Box />本机设备</h3>
    <button
      v-for="d in devices"
      :key="d.id"
      class="peer-device"
      :disabled="d.displayOnly && !embedded"
      @click="
        manage && !d.displayOnly ? emit('edit', d.id) : emit('inspect', d.id)
      "
    >
      <NetworkIcon :device="d" />{{ d.name
      }}<span class="push">{{ deviceStatus(d) }}</span
      ><ChevronRight />
    </button>
  </Card>
  <Card as="section" size="panel" v-else-if="!failed" role="status">
    {{ loaded ? "暂无主机" : "正在读取主机信息…" }}
  </Card>
  <OptionSheet
    :open="!!host"
    :title="deviceId ? '设备详情' : '主机详情'"
    :busy="saving"
    :back="deviceId ? '返回所属主机' : undefined"
    @back="choose(selected)"
    @close="choose('')"
  >
    <div v-if="failed" role="alert" class="stale-note">
      主机连接中断，以下为上次读取结果。<Button
        variant="link"
        size="inline"
        @click="load"
        >重试</Button
      >
    </div>
    <div
      v-if="routeHosts.length"
      class="route flex items-center flex-wrap text-muted-foreground text-xs px-6.5 py-3.5 border-b border-b-hairline"
      aria-label="连接路径"
    >
      <span>{{ host?.online && !failed ? "连接路径" : "上次路径" }}</span>
      <template v-for="(step, i) in routeHosts" :key="step.id">
        <span
          class="leg"
          v-if="i"
          :class="{ vpn: step.transport === 'tailscale' }"
        >
          {{
            step.transport === "lan"
              ? "局域网"
              : step.transport === "tailscale"
                ? "Tailscale"
                : "未连接"
          }}
          <ChevronRight aria-hidden="true" />
        </span>
        <button type="button" :title="step.name" @click="choose(step.id)">
          {{ step.name }}
        </button>
      </template>
    </div>
    <div
      v-if="host && deviceId"
      class="details wrap-anywhere px-6.5 py-6 @container min-w-0"
    >
      <template v-if="leaf">
        <div class="heading">
          <span class="hardware grid place-items-center w-14 flex-none h-13"
            ><NetworkIcon :device="leaf"
          /></span>
          <div class="identity flex-1 min-w-0">
            <h2>{{ leaf.name }}</h2>
            <div class="sub">
              <template v-if="routes.length > 1"
                >{{ routes.filter(available).length }} /
                {{ routes.length }} 条连接在线</template
              >
              <template v-else
                >{{ host.name }} · {{ deviceActivity(host, leaf) }}</template
              >
            </div>
          </div>
        </div>
        <section v-if="routes.length > 1" class="mt-5">
          <h3 class="font-semibold">设备连接</h3>
          <div
            v-for="o in routes"
            :key="target(o)"
            class="flex flex-wrap items-center justify-between gap-2 border-b py-3"
          >
            <div>
              <strong>{{ o.host.name }}</strong>
              {{ deviceActivity(o.host, o.device) }}
              <p class="text-muted-foreground text-xs">
                {{ o.host.local ? "本机" : o.host.state }}
              </p>
            </div>
            <Button
              variant="soft"
              v-if="o.host.local && manage && !o.device.displayOnly"
              @click="emit('edit', o.device.id)"
              >编辑配置</Button
            >
            <Button
              variant="soft"
              :disabled="failed || !!snapshotAt || !available(o)"
              @click="follow(o)"
              :aria-label="'经' + o.host.name + '查看设备'"
              >查看设备 <ChevronRight
            /></Button>
          </div>
          <p class="note">
            选择连接后查看该主机的队列和控制项。切换连接不会重发指令。
          </p>
        </section>
        <template v-else>
          <p v-if="!host.local" class="note">
            设备连接和模板由「{{ host.name }}」管理。
          </p>
          <Button
            variant="soft"
            v-if="(!manage || embedded) && host.online && !failed"
            class="edit"
            @click="inspect"
          >
            查看设备 <ChevronRight /> </Button
        ></template>
      </template>
      <p v-else>该主机已不再提供此设备。</p>
    </div>
    <details v-if="host && !deviceId" class="icon-settings" :key="host.id">
      <summary>主机图标 · {{ iconTitle(host.platform) }}</summary>
      <div>
        <NetworkIcon :platform="host.platform" />
        <label
          v-for="(options, field) in { shape: shapes, system: systems }"
          :key="field"
        >
          {{ field === "shape" ? "设备外形" : "操作系统" }}
          <NativeSelect
            class="w-full min-w-0 h-10"
            :model-value="preference(host.id, field)"
            @change="selectIcon(host.id, field, $event)"
          >
            <option value="">自动识别</option>
            <option v-for="(label, key) in options" :key="key" :value="key">
              {{ label }}
            </option>
          </NativeSelect>
        </label>
      </div>
      <p class="icon-hint" :role="iconError ? 'alert' : undefined">{{
        iconError
          ? "无法保存，请检查浏览器存储权限"
          : "仅在此浏览器生效，选择自动识别可重置。"
      }}</p>
    </details>
    <div
      class="details nodes wrap-anywhere px-6.5 py-6 @container min-w-0"
      v-if="!deviceId && current"
      :key="current.nodeId"
    >
      <div class="heading">
        <span class="hardware grid place-items-center w-14 flex-none h-13"
          ><NetworkIcon :platform="host?.platform"
        /></span>
        <div class="identity flex-1 min-w-0">
          <div class="row">
            <h2>{{ remote?.name || current.name }}</h2>
            <span
              class="state text-2xs bg-success-soft text-success"
              :class="{ stale: failed || !current.online }"
              >{{
                failed ? "连接中断" : current.online ? "在线" : "离线"
              }}</span
            >
          </div>
          <div class="sub">
            {{ current.studioName }}　/　{{ current.locationName }}
            <template v-if="remote && current.name !== remote.name">
              · {{ current.name }}</template
            >
          </div>
        </div>
        <Button
          variant="soft"
          v-if="editable && !draft"
          class="edit"
          @click="edit"
        >
          <Pencil />编辑名称
        </Button>
        <span class="sub" v-else-if="!current.local && !remote?.managedMember"
          >主机信息仅查看</span
        >
      </div>
      <form
        v-if="draft && draft.nodeId === current.nodeId && editable"
        @submit.prevent="save"
      >
        <label
          >地点名称<Input
            v-model="draft.locationName"
            required
            maxlength="40"
            :disabled="saving"
        /></label>
        <label
          >节点名称<Input
            v-model="draft.name"
            required
            maxlength="40"
            :disabled="saving"
        /></label>
        <div class="actions">
          <Button
            variant="secondary"
            type="button"
            :disabled="saving"
            @click="draft = undefined"
          >
            取消</Button
          ><Button
            type="submit"
            class="save"
            :disabled="
              saving || !draft.name.trim() || !draft.locationName.trim()
            "
          >
            {{ saving ? "保存中…" : "保存" }}
          </Button>
        </div>
        <p class="error" role="alert" v-if="warning">{{ warning }}</p>
      </form>
      <p v-if="notice" role="status">{{ notice }}</p>
      <div class="metadata flex flex-wrap mx-0 my-4.5">
        <span>{{
          current.role === "shared"
            ? "共享节点"
            : current.role === "standalone"
              ? "独立节点"
              : current.role === "primary"
                ? "主节点"
                : "普通节点"
        }}</span>
        <span>Labtender v{{ current.version }}</span
        ><span>运行 {{ duration(current.system.uptime) }}</span>
        <span>最近上报 {{ fmt.format(current.updated * 1000) }}</span>
      </div>
      <p v-if="remote && !current.online && !failed" class="offline-note">
        主机离线，资源和设备数据来自上次上报。
      </p>
      <div class="resources grid grid-cols-3 gap-3">
        <div v-for="r in resources" :key="r.label">
          <div class="row">
            <component :is="r.icon" />{{ r.label
            }}<b class="push">{{ r.value }}%</b>
          </div>
          <Progress aria-hidden="true" class="track" :model-value="r.value" />
          <div
            class="resource-info flex flex-wrap gap-x-2.5 gap-y-0.5 text-2xs"
          >
            {{ r.caption }}<span v-if="r.free">可用 {{ r.free }}</span>
          </div>
        </div>
      </div>
      <ReplicaStatus
        v-if="!remote?.via && (current.sync || remote?.copy)"
        :local="current.local"
        :name="remote?.name || current.name"
        :data="current.sync"
        :incoming="remote?.copy"
        :stale="failed"
      />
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
          <h3><Network />{{ current.local ? "网络连接" : "连接与更新" }}</h3>
          <dl>
            <template v-if="remote">
              <dt>{{ remote.via ? "最后一段" : "当前连接" }}</dt>
              <dd>
                {{ host?.online ? transportName(remote.transport) : "未连接" }}
              </dd>
            </template>
            <dt>Tailscale</dt>
            <dd>
              {{
                current.tailscale === "Running"
                  ? "已连接"
                  : current.tailscale === "Surge"
                    ? current.local &&
                      direct?.peers.some(
                        (p) =>
                          !p.via && p.connected && p.transport === "tailscale",
                      )
                      ? "通过 Surge 已连接"
                      : "已检测到 Surge 代理"
                    : current.tailscale === "Stopped"
                      ? "已停止"
                      : current.tailscale === "NeedsLogin"
                        ? "需要登录"
                        : current.tailscale || "未获取"
              }}
            </dd>
            <template v-if="!current.local && current.software">
              <dt>程序更新</dt>
              <dd>{{ updateState }}</dd>
              <dt>更新方式</dt>
              <dd>
                {{
                  current.software.supported
                    ? current.software.auto
                      ? "自动更新"
                      : "仅提醒"
                    : "未启用"
                }}
              </dd>
              <template v-if="current.software.checked">
                <dt>上次检查</dt>
                <dd>{{ fmt.format(current.software.checked * 1000) }}</dd>
              </template>
            </template>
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
                    title="通过 Tailscale 打开完整看板"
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
              <template v-if="current.tailscale !== 'Surge'">
                <dt>虚拟网地址</dt>
                <dd>{{ current.network.tailscale.join("、") || "未获取" }}</dd>
              </template>
            </template>
          </dl>
        </div>
      </div>
      <div class="totals pt-5 border-t border-t-border">
        <h3><Box />设备统计</h3>
        <div class="counts">
          <div v-for="[key, value] in counts" :key="key">
            {{ key }}<b>{{ value }}</b>
          </div>
        </div>
        <div v-if="host" class="device-rows mt-3">
          <p v-if="remote && !remote.devices" class="note">
            尚未收到设备清单。
          </p>
          <p v-else-if="remote && !host.devices.length" class="note">
            {{ host.online ? "暂无共享设备" : "上次收到的设备清单为空" }}
          </p>
          <button
            v-for="d in host.devices"
            :key="d.id"
            class="peer-device"
            @click="openDevice(host.id, d)"
          >
            <NetworkIcon :device="d" />{{ d.name
            }}<span class="push">{{ deviceActivity(host, d) }}</span
            ><ChevronRight />
          </button>
        </div>
      </div>
      <HostPlugins
        v-if="
          remote?.capabilities &&
          host?.online &&
          (remote.capabilities.length ||
            !manage ||
            !remote.managedMember ||
            identityChanged)
        "
        :capabilities="remote.capabilities"
      />
      <RemoteHost
        v-if="
          manage && remote?.managedMember && !identityChanged && host?.online
        "
        :key="host.id"
        :node="host.id"
        :name="host.name"
        @changed="load"
      />
      <Button
        variant="soft"
        v-if="remote && manage"
        class="edit manage"
        @click="openLocal"
      >
        管理本机共享<ChevronRight />
      </Button>
      <div v-if="manage && current.local" class="controls">
        <MeshPanel :hosts="hosts" @changed="load" />
        <HostPlugins
          v-if="current.plugins"
          :plugins="current.plugins"
          @changed="load"
        />
        <SoftwareUpdate />
      </div>
    </div>
    <div
      class="details wrap-anywhere px-6.5 py-6 @container min-w-0"
      v-else-if="!deviceId && host && remote"
    >
      <div class="heading">
        <span class="hardware grid place-items-center w-14 flex-none h-13"
          ><NetworkIcon :platform="host.platform"
        /></span>
        <div class="identity flex-1 min-w-0">
          <h2>{{ host.name }}</h2>
          <div class="sub">{{ host.state }}</div>
        </div>
        <span v-if="!remote.managedMember" class="sub">主机信息仅查看</span>
      </div>
      <HostPlugins
        v-if="
          remote.capabilities &&
          host.online &&
          (remote.capabilities.length ||
            !manage ||
            !remote.managedMember ||
            identityChanged)
        "
        :capabilities="remote.capabilities"
      />
      <p v-if="identityChanged" class="offline-note">
        连接身份已变化，请在本机核对配对信息。
      </p>
      <template v-else>
        <p v-if="!host.online" class="offline-note">
          {{ remote.online ? host.state : "主机离线" }}，{{
            remote.devices?.length
              ? "以下为上次收到的设备。"
              : remote.devices
                ? "上次收到的设备清单为空。"
                : "尚未收到设备清单。"
          }}
        </p>
        <p v-else-if="!remote.devices" class="note">尚未收到设备清单。</p>
        <p v-if="lastHardware" class="note">上次记录 · {{ lastHardware }}</p>
        <p v-if="remote.support === 'unsupported'" class="note">
          对方版本暂不支持主机详情和数据同步，请在对方主机上升级 Labtender。
        </p>
        <p v-else-if="remote.support === 'unavailable'" class="note">
          主机详情暂时无法读取。
        </p>
        <p v-else-if="host.online" class="note">正在等待主机上报详情。</p>
        <ReplicaStatus
          v-if="remote.copy?.recoverable || remote.copy?.damaged"
          :local="false"
          :incoming="remote.copy"
          :name="remote.name"
          :stale="failed"
        />
      </template>
      <button
        v-for="d in host.devices"
        :key="d.id"
        class="peer-device"
        @click="openDevice(host.id, d)"
      >
        <NetworkIcon :device="d" />{{ d.name }}
        <span class="push">{{ deviceActivity(host, d) }}</span><ChevronRight />
      </button>
      <p
        v-if="host.online && !identityChanged && remote.devices?.length === 0"
        class="note"
      >
        暂无共享设备
      </p>
      <RemoteHost
        v-if="
          manage && remote?.managedMember && !identityChanged && host?.online
        "
        :key="host.id"
        :node="host.id"
        :name="host.name"
        @changed="load"
      />
      <Button
        variant="soft"
        v-if="manage"
        class="edit manage"
        @click="openLocal"
      >
        管理本机共享<ChevronRight />
      </Button>
    </div>
  </OptionSheet>
</template>
<style scoped>
.route {
  gap: 5px;
}
.route .leg {
  display: inline-flex;
  align-items: center;
  gap: 1px;
  font-size: 12px;
  color: var(--ready-ink, #008979);
}
.route .leg.vpn {
  color: var(--queue-ink);
}
.route .leg svg {
  color: inherit;
}
.route > span:first-child {
  margin-right: 6px;
}
.route svg {
  width: 14px;
  height: 14px;
}
.route button {
  color: var(--accent-foreground);
  font-weight: 560;
  padding: 3px 2px;
  overflow-wrap: anywhere;
  text-align: start;
}
.route button:hover {
  text-decoration: underline;
}
.route button:last-child {
  color: var(--foreground);
}
h3,
.edit,
.actions,
.peer-device {
  display: flex;
  align-items: center;
  gap: 8px;
}
h3 {
  font-weight: 620;
  font-size: 15px;
}
dt,
.metadata,
.resource-info,
.counts,
.note,
.peer-device span {
  font-size: 13px;
  color: var(--muted-foreground);
  font-weight: 400;
}
.edit svg {
  width: 15px;
}
svg {
  flex: none;
  color: var(--accent-foreground);
}
.icon-settings {
  margin: 16px 26px 0;
  padding: 14px 18px;
  border: 1px solid var(--border);
  border-radius: 16px;
  background: var(--card);
  font-size: 14px;
}
.icon-settings summary {
  cursor: pointer;
  color: var(--primary);
  font-weight: 600;
}
.icon-settings > div {
  display: grid;
  grid-template-columns: 56px repeat(2, minmax(0, 1fr));
  gap: 12px;
  align-items: center;
  margin-top: 16px;
}
.icon-settings div > svg {
  width: 56px;
  height: 48px;
}
.icon-settings label {
  display: grid;
  min-width: 0;
  gap: 6px;
}
.icon-settings .icon-hint {
  margin: 12px 0 0;
  font-size: 12px;
  color: var(--muted-foreground);
}
.icon-settings .icon-hint[role="alert"] {
  color: var(--destructive);
}
@media (max-width: 740px) {
  .icon-settings { margin: 12px 16px 0; padding: 14px; }
}
@media (max-width: 540px) {
  .icon-settings > div { grid-template-columns: 44px minmax(0, 1fr); }
  .icon-settings div > svg { width: 44px; grid-row: 1 / 3; }
}
.hardware :deep(svg) {
  width: 100%;
  height: 100%;
}
.peer-device {
  padding: 12px 0;
  width: 100%;
  border-bottom: 1px solid var(--border);
}
.peer-device:hover {
  color: var(--accent-foreground);
}
.peer-device > :deep(svg:first-child) {
  width: 35px;
  height: 32px;
}
.peer-device span {
  white-space: nowrap;
}
.offline-note {
  background: var(--warning-soft);
  color: var(--warning);
  font-size: 13px;
  border-radius: 10px;
  padding: 10px 12px;
}
.controls {
  margin-top: 22px;
}
.manage {
  margin-top: 24px;
}
.stale-note {
  margin: 16px;
  background: var(--warning-soft);
  color: var(--warning);
  border-radius: 8px;
  padding: 12px;
}
.error button,
.stale-note button {
  color: var(--accent-foreground);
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
  background: var(--accent);
  border-radius: 11px;
  flex: none;
}
.glyph svg {
  width: 24px;
  height: 24px;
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
  border-radius: 20px;
  font-weight: 560;
  padding: 3px 10px;
}
.stale {
  background: var(--warning-soft);
  color: var(--warning);
}
.edit,
.actions button,
.error button {
  color: var(--accent-foreground);
  font-weight: 550;
  padding: 8px 10px;
  border-radius: 7px;
}
.edit {
  border: 1px solid var(--input);
}
.edit:hover,
.actions button:hover {
  background: var(--accent);
}
form {
  display: flex;
  align-items: end;
  gap: 12px;
  flex-wrap: wrap;
  background: var(--background);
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
  color: var(--success);
}
.metadata {
  gap: 5px 18px;
}
.resources > div {
  background: var(--muted);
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
  color: var(--accent-foreground);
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
.counts {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  margin-top: 15px;
}
.counts > div {
  text-align: center;
  border-left: 1px solid var(--border);
}
.counts > div:first-child {
  border: none;
}
.counts b {
  display: block;
  color: var(--foreground);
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
    border-block: 1px solid var(--border);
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
  .route {
    padding: 10px 16px;
  }
  .route > span:first-child {
    width: 100%;
  }
  .details {
    padding: 16px;
  }
}
@media (prefers-reduced-motion: no-preference) {
  /* The sheet already slides in. Moving its full-width contents a second
     time creates a transient horizontal scroll area on narrow screens. */
  .details,
  form {
    animation: reveal-host 0.18s ease-out;
  }
  @keyframes reveal-host {
    from {
      opacity: 0.35;
    }
  }
}
</style>
