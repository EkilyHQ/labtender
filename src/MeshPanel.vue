<script setup lang="ts">
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { onBeforeUnmount, onMounted, ref, nextTick, computed } from "vue";
import {
  ExternalLink,
  Link2,
  Link2Off,
  Monitor,
  Network,
  ShieldCheck,
  Search,
  RefreshCw,
} from "@lucide/vue";

import WorkspaceMembers from "./WorkspaceMembers.vue";
import { transportName, type Transport, type Host } from "./topology";
const props = defineProps<{ hosts?: Host[] }>();
const indirect = computed(() => {
  const hosts = props.hosts ?? [];
  return hosts
    .filter((h) => h.via || h.automatic)
    .map((h) => ({
      ...h,
      parent: hosts.find((parent) => parent.id === h.via)?.name,
    }));
});
const emit = defineEmits<{ changed: [] }>();
type Peer = {
  member?: boolean;
  transport?: Transport;
  id: string;
  name: string;
  node: string;
  key: string;
  online: boolean;
  approved: boolean;
  requesting: boolean;
  connected: boolean;
  changed: boolean;
};
type Directory = {
  workspaceInvalid?: boolean;
  workspace?: InstanceType<typeof WorkspaceMembers>["$props"]["scope"];
  lan?: boolean;
  lanEnabled?: boolean;
  seconds?: number;
  receipt?: string;
  paused?: boolean;
  overlayOnly?: boolean;
  canOverlayOnly?: boolean;
  lanError?: boolean;
  tailscale?: boolean;
  tailscaleProxy?: "Surge" | null;
  enabled: boolean;
  ready: boolean;
  backend?: string;
  mismatch: boolean;
  key: string;
  name: string;
  peers: Peer[];
};
type Choice =
  | { action: "pair" | "remove"; peer: Peer }
  | { action: "disable"; peer?: never };
const state = ref<Directory>();
const memberPanel = ref<InstanceType<typeof WorkspaceMembers>>();
function canInvite(node: string) {
  const workspace = state.value?.workspace;
  return (
    !workspace?.revoked &&
    !workspace?.readOnly &&
    workspace?.candidates?.some((item) => item.node === node)
  );
}
const other = computed(
  () =>
    state.value?.peers.filter(
      (p) => !p.member && (!state.value?.workspace || p.approved),
    ) ?? [],
);
const elsewhere = computed(() =>
  indirect.value.filter(
    (h) => !state.value?.workspace?.members?.some((m) => m.node === h.id),
  ),
);
const editable = computed(() =>
  state.value && (state.value.lanEnabled || state.value.overlayOnly)
    ? state.value.peers
        .filter((p) => p.member && !p.changed && !p.connected)
        .map((p) => p.node)
    : [],
);
function setAddress(node: string) {
  const peer = state.value?.peers.find((p) => p.node === node);
  if (peer) address(peer);
}
function refreshWorkspace() {
  active?.abort();
  active = undefined;
  void update();
  emit("changed");
}
const failed = ref(false);
const message = ref("");
const pending = ref(false);
const dialog = ref<HTMLDialogElement>();
const choice = ref<Choice>();
const ready = computed(
  () => state.value?.ready && !state.value.mismatch && !failed.value,
);
const tip = computed(() => {
  if (state.value?.tailscaleProxy === "Surge")
    return "已检测到 Surge。可通过工作室邀请跨网络加入。";
  switch (state.value?.backend) {
    case "NeedsLogin":
      return "请打开 Tailscale，使用受邀账号登录同一个网络。登录后这里会自动更新。";
    case "NeedsMachineAuth":
      return "请让网络管理员在 Tailscale 中批准这台电脑。";
    case "Stopped":
      return "请打开 Tailscale 并连接网络。";
    case "Starting":
      return "Tailscale 正在连接，请稍候。";
    case "Running":
      return "正在等待本机的 Tailscale IPv4 地址。";
    case "Unavailable":
      return "暂时无法读取 Tailscale 状态，请检查 Tailscale 服务是否正在运行。";
    default:
      return "两台主机登录同一个 Tailscale 网络后，这里会自动更新。安装前也可以先添加本地设备。";
  }
});
const sameKey = computed(() => {
  const picked = choice.value;
  if (!picked || picked.action === "disable") return true;
  const p = picked.peer;
  return state.value?.peers.some(
    (row) =>
      row.id === p.id &&
      row.key === p.key &&
      row.node === p.node &&
      (picked.action === "remove" ? row.approved : row.online && !row.approved),
  );
});
const fingerprint = (key: string) =>
  key.slice(0, 16).toUpperCase().match(/.{4}/g)?.join(" ");
function status(peer: Peer) {
  if (peer.changed) return "身份有变";
  if (peer.connected && ready.value) return "已连接";
  if (!peer.online || !ready.value) return "离线";
  if (peer.approved) return peer.requesting ? "连接中" : "等对方确认";
  return peer.requesting ? "邀请你配对" : "可配对";
}
function address(peer: Peer) {
  const ip = window.prompt(
    "请输入对方的 Tailscale IPv4 地址。连接前仍会验证配对密钥。",
  );
  if (ip?.trim()) void update("overlay", peer, ip.trim());
}
let timer: number;
let active: AbortController | undefined;
async function update(
  action?:
    | "keep"
    | "overlay"
    | "enable"
    | "enableOverlay"
    | "overlayOnly"
    | "pause"
    | "lan"
    | Choice["action"],
  peer?: Peer,
  ip?: string,
) {
  if (pending.value || (!action && active)) return;
  active?.abort();
  const request = (active = new AbortController());
  if (action) {
    pending.value = true;
    message.value = "";
  }
  const timeout = window.setTimeout(() => request.abort(), 8000);
  try {
    const res = await fetch("/manage/mesh", {
      signal: request.signal,
      cache: "no-store",
      ...(action
        ? {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-Labtender": "manage",
            },
            body: JSON.stringify({
              action,
              ip,
              receipt: action === "keep" ? state.value?.receipt : undefined,
              ...(action === "lan" ? { enabled: true } : {}),
              ...(peer ? { id: peer.id, node: peer.node, key: peer.key } : {}),
            }),
          }
        : {}),
    });
    const data = await res.json();
    if (active !== request) return;
    if (!res.ok || !Array.isArray(data.peers)) {
      if (action && typeof data.detail === "string")
        message.value = data.detail;
      throw Error();
    }
    state.value = data;
    failed.value = false;
    if (action) {
      dialog.value?.close();
      emit("changed");
    }
  } catch {
    if (active !== request) return;
    if (action) message.value ||= "未收到确认，请刷新后核对连接状态。";
    else failed.value = true;
  } finally {
    clearTimeout(timeout);
    if (active === request) {
      active = undefined;
      pending.value = false;
    }
  }
}
async function ask(selection: Choice) {
  choice.value = selection;
  message.value = "";
  await nextTick();
  dialog.value?.showModal();
}
onMounted(() => {
  update();
  timer = window.setInterval(() => {
    if (!document.hidden) update();
  }, 3500);
});
onBeforeUnmount(() => {
  clearInterval(timer);
  active?.abort();
  active = undefined;
});
</script>
<template>
  <Card
    as="section"
    size="panel"
    class="mesh px-4 py-3 rounded-lg"
    aria-label="共享实验室"
  >
    <div class="row line">
      <Network class="mark text-accent-foreground" aria-hidden="true" />
      <h3>共享实验室</h3>
      <Badge
        variant="status"
        v-if="state || failed"
        class="badge"
        :data-tone="ready && !state?.paused ? 'ready' : 'neutral'"
      >
        <i />{{
          failed
            ? "连接中断"
            : state?.paused
              ? "已暂停"
              : ready
                ? state?.overlayOnly
                  ? state.tailscale || state.tailscaleProxy
                    ? "仅用 Tailscale"
                    : "等待 Tailscale"
                  : state?.lan && (state?.lanEnabled || !state?.enabled)
                    ? "局域网可用"
                    : state?.tailscale === false
                      ? "等待连接"
                      : "Tailscale 已连接"
                : state?.workspaceInvalid
                  ? "共享已暂停"
                  : state?.mismatch
                    ? "身份有变"
                    : "网络未连接"
        }}
      </Badge>
      <Button
        variant="link"
        size="action"
        v-if="failed"
        class="push"
        @click="update()"
      >
        <RefreshCw />重试
      </Button>
      <span
        v-else-if="
          state?.enabled && state.tailscaleProxy === 'Surge' && !state.paused
        "
        class="push proxy-note block font-normal text-muted-foreground"
        >已检测到 Surge</span
      >
      <Button
        v-else-if="ready && !state?.enabled"
        class="primary push"
        :disabled="pending"
        @click="update('enable')"
      >
        开启发现
      </Button>
      <a
        v-else-if="
          state && !state.enabled && !state.backend && !state.tailscaleProxy
        "
        class="push"
        href="https://tailscale.com/download"
        target="_blank"
        rel="noreferrer"
        >安装 Tailscale <ExternalLink
      /></a>
    </div>
    <p v-if="failed" role="alert">暂时无法读取组网状态，正在重试。</p>
    <p v-else-if="!state">正在检查主机网络…</p>
    <p v-else-if="state.workspaceInvalid" class="error" role="alert">
      工作室成员记录校验失败。已暂停主机间连接并保留原文件，请恢复本机备份后重启。
    </p>
    <p v-else-if="state.mismatch" class="error">
      本机的 Tailscale
      身份已变更，连接已停用。请恢复原账号，或关闭共享后重新配对。
    </p>
    <p v-else-if="!state.ready">{{ tip }}</p>
    <p v-else-if="!state.enabled">
      开启发现后，可创建工作室或接受邀请。
      <template v-if="state.canOverlayOnly"
        >校园网等公共网络建议仅用 Tailscale，不在局域网广播。</template
      >
      <template v-else>请仅在可信局域网开启发现。</template>
    </p>
    <button
      v-if="ready && state?.canOverlayOnly && !state.enabled"
      class="overlay-option"
      :disabled="pending"
      @click="update('enableOverlay')"
    >
      <ShieldCheck />仅用 Tailscale 开启
    </button>
    <template v-if="state?.enabled && !state.workspaceInvalid">
      <p v-if="!state.workspace && state.peers.some((p) => p.approved)">
        工作室成员可经已配对的主机查看现场画面、管理队列和操作设备。每次开印仍需本人核对打印板和耗材。
      </p>
      <div v-if="state.seconds != null" role="status">
        {{ state.seconds }} 秒内未确认将恢复原连接
        <Button
          variant="soft"
          :disabled="pending || !state.receipt || failed"
          @click="update('keep')"
          >保留新设置</Button
        >
      </div>
      <fieldset
        v-if="state.lanEnabled !== undefined && !state.mismatch"
        class="modes min-w-0 p-0 mx-0 my-4"
        :disabled="
          pending ||
          failed ||
          state.seconds != null ||
          !!state.workspace?.readOnly
        "
      >
        <legend>工作室连接</legend>
        <button
          v-for="mode in [
            {
              action: 'lan',
              label: '自动选择（推荐）',
              hint: '优先局域网，不可用时尝试 Tailscale。',
              selected: state.lanEnabled,
            },
            {
              action: 'overlayOnly',
              label: '仅 Tailscale',
              hint:
                state.canOverlayOnly || state.overlayOnly
                  ? '适合校园网、酒店等公共网络。'
                  : '请先连接 Tailscale。',
              selected: state.overlayOnly,
            },
            {
              action: 'pause',
              label: '暂停连接',
              hint: '暂时断开，保留工作室成员身份。',
              selected: state.paused,
            },
          ] as const"
          :key="mode.action"
          type="button"
          :aria-pressed="!!mode.selected"
          :disabled="
            (mode.action === 'overlayOnly' && !state.canOverlayOnly) ||
            (mode.action === 'pause' && state.paused === undefined)
          "
          @click="!mode.selected && update(mode.action)"
        >
          <span
            >{{ mode.label
            }}<span class="mode-note block font-normal text-muted-foreground">{{
              mode.hint
            }}</span></span
          >
        </button>
        <p v-if="state.overlayOnly">
          已停止局域网的工作室广播和直连。看板访问范围保持不变。
        </p>
        <p v-if="state.lanError && !state.paused" role="alert">
          工作室监听失败，请检查 TCP 18742。
        </p>
      </fieldset>
      <WorkspaceMembers
        ref="memberPanel"
        v-if="state.workspace"
        :scope="state.workspace"
        :disabled="pending || !ready || !!state.workspace.readOnly"
        :can-address="editable"
        @refresh="refreshWorkspace"
        @address="setAddress"
      />
      <p v-if="state.workspace && other.length" class="looking">
        已有连接 · 尚未加入工作室
      </p>
      <div
        v-if="ready && !state.workspace"
        class="local text-xs text-muted-foreground"
      >
        <span>本机</span><b>{{ state.name }}</b
        ><span>配对码</span><code>{{ fingerprint(state.key) }}</code>
      </div>
      <div
        v-for="p in other"
        :key="p.id"
        class="peer grid items-center gap-3.5 border-t border-t-hairline mt-3.5 pt-3.5"
      >
        <span
          class="symbol w-9 h-9 grid place-items-center bg-accent text-accent-foreground rounded-md"
          ><Monitor aria-hidden="true"
        /></span>
        <div class="peer-name">
          <b
            >{{ p.name }}
            <span
              v-if="p.transport"
              class="transport text-2xs text-muted-foreground font-medium"
              >{{ transportName(p.transport) }}</span
            ></b
          >
          <code>{{ fingerprint(p.key) }}</code>
          <Button
            variant="link"
            size="action"
            v-if="!p.changed && canInvite(p.node)"
            class="subtle"
            :disabled="pending || !ready"
            @click="memberPanel?.inviteNode(p.node)"
            >邀请加入</Button
          >
          <Button
            variant="link"
            size="action"
            class="subtle"
            v-if="
              (state.lanEnabled || state.overlayOnly) &&
              p.approved &&
              !p.changed &&
              !p.connected
            "
            :disabled="pending"
            @click="address(p)"
            >设置 Tailscale 地址</Button
          >
        </div>
        <Badge
          variant="status"
          class="badge"
          :data-tone="
            p.connected && ready
              ? 'ready'
              : p.changed
                ? 'warning'
                : !p.online || !ready
                  ? 'neutral'
                  : 'printing'
          "
          >{{ status(p) }}</Badge
        >
        <Button
          variant="link"
          size="action"
          v-if="p.approved"
          class="subtle"
          :disabled="pending"
          @click="ask({ action: 'remove', peer: p })"
        >
          <Link2Off />解除配对
        </Button>
        <Button
          v-else
          class="primary"
          :disabled="pending || !ready || !p.online"
          @click="ask({ action: 'pair', peer: p })"
        >
          <Link2 />配对
        </Button>
      </div>
      <template v-if="state.enabled && elsewhere.length">
        <p>{{ state.workspace ? "其他已发现主机" : "其他工作室主机" }}</p>
        <div
          v-for="h in elsewhere"
          :key="h.id"
          class="peer indirect grid items-center gap-3.5 border-t border-t-hairline mt-3.5 pt-3.5"
        >
          <span
            class="symbol w-9 h-9 grid place-items-center bg-accent text-accent-foreground rounded-md"
            ><Monitor aria-hidden="true"
          /></span>
          <div class="peer-name">
            <b>{{ h.name }}</b
            ><span
              class="transport text-2xs text-muted-foreground font-medium"
              >{{
                h.automatic
                  ? "自动直连 · " + transportName(h.transport!)
                  : "经 " + h.parent
              }}</span
            >
          </div>
          <Badge
            variant="status"
            class="badge"
            :data-tone="ready && h.online ? 'ready' : 'neutral'"
            >{{ ready && h.online ? "在线" : "离线" }}</Badge
          >
          <Button
            variant="link"
            size="action"
            v-if="h.online && canInvite(h.id)"
            class="subtle"
            :disabled="pending || !ready"
            @click="memberPanel?.inviteNode(h.id)"
            >邀请加入</Button
          >
        </div>
      </template>
      <p
        class="looking"
        v-if="ready && !state.workspace && !state.peers.length"
      >
        <Search />正在寻找其他主机，请在对方的「设置 → 工作室」中点开本机，也开启发现。
      </p>
      <p v-if="state.peers.some((p) => p.changed)" class="error">
        {{
          state.workspace?.group
            ? "对方身份已变化。核实后，请先移出旧身份，再邀请新主机。"
            : "对方身份已经变化。请先核实，再解除原配对并重新连接。"
        }}
      </p>
    </template>
    <Button
      variant="link"
      size="action"
      v-if="state?.enabled"
      class="leave"
      :disabled="
        pending ||
        failed ||
        state.workspaceInvalid ||
        !!state.workspace?.readOnly
      "
      @click="ask({ action: 'disable' })"
    >
      {{ state.workspace?.group ? "退出工作室" : "关闭共享" }}
    </Button>
    <p v-if="message && !choice" class="error" role="alert">{{ message }}</p>
    <dialog
      v-if="choice"
      ref="dialog"
      aria-labelledby="pair-title"
      @cancel="pending && $event.preventDefault()"
      @close="
        choice = undefined;
        message = '';
      "
    >
      <h3 id="pair-title" class="row">
        <ShieldCheck class="mark text-accent-foreground" />{{
          choice.action === "pair"
            ? "确认配对"
            : choice.action === "remove"
              ? "解除配对"
              : state?.workspace?.group
                ? "退出工作室"
                : "关闭共享"
        }}
      </h3>
      <template v-if="choice.action === 'pair'">
        <p>请核对下方主机名和配对码，确认与对方屏幕上显示的一致。</p>
        <div class="verify grid gap-1.5 bg-muted p-3.5 rounded-lg">
          <b>{{ choice.peer.name }}</b><code>{{
            fingerprint(choice.peer.key)
          }}</code>
        </div>
        <p>
          配对后，双方有看板管理权限的人都能查看现场画面、任务、耗材和文件（含暂存的
          3MF），上传文件、管理队列、控制设备并发起打印。每次开印仍需本人核对打印板和耗材。
        </p>
        <p>
          工作室内经双方连接的其他主机也能查看现场画面、管理队列和操作设备。请只与信任的工作室配对。
        </p>
        <p>
          双方自动保留
          3MF、历史、队列记录、耗材和模板的恢复副本。默认不含访问码和清床照片。停止共享后已有副本仍会保留。
        </p>
      </template>
      <p v-else>
        {{
          choice.peer
            ? "停止与 " + choice.peer.name + " 共享设备"
            : "关闭发现并清除本机的成员身份与已有连接"
        }}。停止同步，保留双方的打印任务、队列、缓存和已有恢复副本。
      </p>
      <p v-if="choice.action === 'disable' && state?.workspace?.group">
        退出后，本机需要重新获邀才能加入。请在其他成员上移出本机的旧身份。
      </p>
      <p v-if="!sameKey || failed" class="error" role="alert">
        连接状态已变化，请返回列表核对。
      </p>
      <p v-else-if="message" class="error" role="alert">{{ message }}</p>
      <div class="actions justify-end gap-4.5 mt-4.5">
        <Button variant="secondary" :disabled="pending" @click="dialog?.close()"
          >取消</Button
        >
        <Button
          :variant="choice.action === 'pair' ? 'default' : 'confirm'"
          :disabled="pending || failed || !sameKey"
          @click="update(choice.action, choice.peer)"
        >
          {{
            choice.action === "pair"
              ? "确认配对"
              : choice.action === "remove"
                ? "确认解除"
                : state?.workspace?.group
                  ? "确认退出"
                  : "确认关闭"
          }}
        </Button>
      </div>
    </dialog>
  </Card>
</template>
<style scoped>
.mesh {
  margin: 0 0 var(--gap);
  box-shadow: none;
}
.overlay-option {
  font-size: 13px;
  color: var(--accent-foreground);
  padding-inline: 0;
}
.modes {
  border: 0;
}
.modes legend {
  font-size: 14px;
  font-weight: 600;
  padding: 0;
  margin-bottom: 6px;
}
.modes button {
  border-radius: 10px;
  color: var(--foreground);
  display: flex;
  align-items: center;
  width: 100%;
  gap: 12px;
  height: auto;
  padding: 10px;
  text-align: left;
  justify-content: flex-start;
  white-space: normal;
  font-size: 14px;
}
.modes button::before {
  content: "";
  width: 16px;
  height: 16px;
  flex: none;
  border-radius: 50%;
  box-sizing: border-box;
  border: 1px solid currentColor;
}
.modes button[aria-pressed="true"] {
  background: color-mix(in srgb, var(--accent-foreground) 8%, transparent);
  color: var(--accent-foreground);
}
.modes button[aria-pressed="true"]::before {
  border-width: 5px;
}
.mode-note,
.proxy-note {
  font-size: 12px;
  line-height: 1.6;
}
.leave {
  color: var(--destructive);
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--hairline);
  width: 100%;
  justify-content: center;
}
.line,
.local {
  flex-wrap: wrap;
}
h3 {
  font-size: 17px;
}
p {
  color: var(--muted-foreground);
  margin: 7px 0 0;
  font-size: 13px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.mesh p.error {
  color: var(--warning);
}
button:not([data-slot]),
a,
.local,
.looking,
.actions {
  display: flex;
  align-items: center;
  gap: 6px;
}
button:not([data-slot]),
a {
  min-height: 36px;
  color: var(--accent-foreground);
  font-size: 13px;
  font-weight: 600;
  text-decoration: none;
  white-space: nowrap;
}
button:not([data-slot]) svg,
a svg {
  width: 15px;
  height: 15px;
}
.subtle {
  color: var(--muted-foreground);
}
.subtle:hover,
a:hover {
  color: var(--accent-foreground);
  text-decoration: underline;
}
.local {
  margin: 5px 0;
  gap: 5px 9px;
}
.local b {
  color: var(--foreground);
  margin-right: 9px;
}
b {
  overflow-wrap: anywhere;
}
code {
  font-family: ui-monospace, Consolas, monospace;
  font-size: 13px;
  letter-spacing: 0.02em;
  white-space: nowrap;
}
.peer {
  grid-template-columns: auto minmax(0, 1fr) auto auto;
}
.peer-name {
  display: grid;
  gap: 2px;
}
.peer-name code {
  color: var(--muted-foreground);
  font-size: 12px;
}
.looking {
  padding-top: 12px;
  border-top: 1px solid var(--hairline);
  margin-top: 14px;
}
dialog {
  background: var(--card);
  color: var(--foreground);
  width: min(430px, calc(100% - 24px));
  padding: 22px;
  border: 1px solid var(--border);
  border-radius: var(--panel-radius);
  box-shadow: 0 20px 60px #07132838;
}
dialog::backdrop {
  background: #10213d66;
  backdrop-filter: blur(5px);
}
dialog p {
  font-size: 14px;
  margin-block: 14px;
}
.verify code {
  color: var(--accent-foreground);
  font-size: 16px;
  font-weight: 600;
}
@media (max-width: 580px) {
  .mesh {
    padding: 14px;
  }
  .peer {
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 6px;
  }
  .symbol {
    display: none;
  }
  .peer > button {
    grid-column: 2;
    grid-row: 1 / 3;
    justify-self: end;
  }
  .peer .badge {
    grid-column: 1;
    grid-row: 2;
  }
  .peer-name code {
    font-size: 11px;
  }
  .local {
    margin: 8px 0;
  }
  .verify code {
    font-size: 14px;
  }
}
</style>
