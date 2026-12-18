<script setup lang="ts">
import { computed, ref, nextTick } from "vue";
import {
  Check,
  Copy,
  Laptop,
  Monitor,
  Network,
  ShieldCheck,
  UserPlus,
  UserMinus,
  X,
} from "lucide-vue-next";
import { transportName, type Transport } from "./topology";

type Identity = { node: string; name: string; fingerprint: string };
type Member = Identity & {
  online?: boolean;
  via?: string;
  transport?: Transport;
};
type Candidate = Identity & { code: string };
type Version = { group: string; version: string };
type Preview = Version & { by: Identity; members: Identity[] };
type Workspace = {
  local: Identity;
  group?: string;
  version?: string;
  problem?: string;
  revoked?: boolean;
  readOnly?: boolean;
  code?: string;
  invitations?: (Preview & { id: string })[];
  members?: Member[];
  candidates?: Candidate[];
};
type Mode =
  | "create"
  | "join"
  | "invite"
  | "review"
  | "confirm"
  | "manage"
  | "remove"
  | "ticket";
const props = defineProps<{
  scope: Workspace;
  disabled: boolean;
  canAddress: string[];
}>();
const emit = defineEmits<{ refresh: []; address: [node: string] }>();
const panel = ref<HTMLDialogElement>();
const mode = ref<Mode>();
const working = ref(false);
const message = ref("");
const copied = ref(false);
const pasted = ref("");
const ticket = ref("");
const subject = ref<Identity>();
const preview = ref<Preview>();
const version = ref<Partial<Version>>({});
const changed = computed(
  () =>
    version.value.group !== props.scope.group ||
    version.value.version !== props.scope.version,
);
const title: Record<Mode, string> = {
  create: "创建工作室",
  join: "加入工作室",
  invite: "邀请主机",
  review: "确认加入工作室",
  confirm: "确认邀请",
  manage: "成员详情",
  remove: "移出工作室",
  ticket: "专属邀请",
};
const display = (value: string) =>
  value
    .toUpperCase()
    .match(/.{1,4}/g)
    ?.join(" ");
const members = computed(() =>
  (props.scope.members ?? []).filter((m) => m.node !== props.scope.local.node),
);
function routeText(h: Member) {
  if (!h.online) return "等待对方加入或重连";
  if (h.via) {
    const via = members.value.find((m) => m.node === h.via);
    return "经 " + (via?.name ?? "其他成员") + " 中转";
  }
  if (h.transport === "lan") return "局域网直连";
  return h.transport ? "自动直连 · " + transportName(h.transport) : "已连接";
}
async function open(view: Mode, person?: Identity) {
  mode.value = view;
  subject.value = person;
  preview.value = undefined;
  version.value = { group: props.scope.group, version: props.scope.version };
  message.value = pasted.value = ticket.value = "";
  copied.value = false;
  await nextTick();
  panel.value?.showModal();
}
async function copy(text: string) {
  message.value = "";
  try {
    await navigator.clipboard.writeText(text);
    copied.value = true;
  } catch {
    panel.value
      ?.querySelector<HTMLTextAreaElement>("textarea[readonly]")
      ?.select();
    message.value = "浏览器无法访问剪贴板，请手动复制已选中的内容。";
  }
}
async function send(action: string, fields: Record<string, unknown> = {}) {
  if (working.value || props.disabled || changed.value) return;
  message.value = "";
  working.value = true;
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 10000);
  try {
    const res = await fetch("/manage/workspace", {
      method: "POST",
      cache: "no-store",
      signal: controller.signal,
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({ action, ...version.value, ...fields }),
    });
    const data = await res.json();
    if (!res.ok) {
      message.value =
        typeof data.detail === "string"
          ? data.detail
          : "未能验证，请重新核对。";
      if (res.status === 409) emit("refresh");
      return;
    }
    copied.value = false;
    if (action === "inspect") {
      subject.value = data;
      mode.value = "confirm";
    } else if (action === "preview") {
      preview.value = data;
      mode.value = "review";
    } else if (data.ticket) {
      ticket.value = data.ticket;
      mode.value = "ticket";
      emit("refresh");
    } else {
      panel.value?.close();
      emit("refresh");
    }
  } catch {
    message.value = "未收到确认，请关闭后核对成员列表。";
    emit("refresh");
  } finally {
    clearTimeout(timer);
    working.value = false;
  }
}
function select(person: Candidate) {
  pasted.value = person.code;
  subject.value = person;
  mode.value = "confirm";
  message.value = "";
}
function inviteNode(node: string) {
  if (working.value || props.disabled || props.scope.revoked) return;
  const candidate = props.scope.candidates?.find((c) => c.node === node);
  if (!candidate) return;
  void open("confirm", candidate);
  pasted.value = candidate.code;
}
defineExpose({ inviteNode });
async function review(offer: Preview & { id: string }) {
  await open("review");
  preview.value = offer;
}
function join() {
  const offer = preview.value!;
  void send("join", {
    group: offer.group,
    version: offer.version,
    ...("id" in offer ? { id: offer.id } : { code: pasted.value.trim() }),
  });
}
</script>

<template>
  <div class="membership">
    <div class="heading">
      <Network aria-hidden="true" />
      <b>工作室成员</b>
      <span v-if="scope.group && !scope.revoked" class="count"
        >{{ scope.members?.length }} 台</span
      >
      <div v-if="!scope.readOnly" class="buttons">
        <template v-if="!scope.group">
          <button :disabled="disabled" @click="open('create')">
            创建工作室
          </button>
          <button class="primary" :disabled="disabled" @click="open('join')">
            加入工作室
          </button>
        </template>
        <button
          class="primary"
          v-else-if="!scope.revoked"
          :disabled="disabled"
          @click="open('invite')"
        >
          <UserPlus />邀请主机
        </button>
      </div>
    </div>
    <p v-if="scope.readOnly">
      成员变更请在这台主机上操作。远程管理可通过 SSH 隧道打开本机管理页面。
    </p>
    <p v-if="scope.problem" class="error" role="alert">{{ scope.problem }}</p>
    <p v-if="scope.revoked" role="status">
      本机已被移出工作室。重新加入需关闭共享后再次开启发现，使用新身份申请加入。
    </p>
    <template v-else-if="!scope.group">
      <p>
        只需加入一次。同一工作室的主机会自动互连，任一成员都能邀请或移出其他主机。
      </p>
      <div v-for="offer in scope.invitations" :key="offer.id" class="person">
        <span class="symbol"><UserPlus /></span>
        <div>
          <b>{{ offer.by.name }} 邀请你加入工作室</b
          ><span class="caption"
            >工作室 {{ display(offer.group.slice(0, 12)) }}</span
          >
        </div>
        <button :disabled="disabled" @click="review(offer)">查看邀请</button>
      </div>
    </template>
    <template v-else>
      <p>
        所有成员权限相同，均可邀请或移出其他主机。直连不可用时，设备请求可经其他成员中转。
      </p>
      <div class="person">
        <span class="symbol"><Laptop /></span>
        <div>
          <b>{{ scope.local.name }}</b><span class="caption"
            >工作室 {{ display(scope.group.slice(0, 12)) }}</span
          >
        </div>
        <span class="badge" data-tone="printing">本机</span>
      </div>
      <div v-for="m in members" :key="m.node" class="person">
        <span class="symbol"><Monitor /></span>
        <div>
          <b>{{ m.name }}</b><span class="caption">{{ routeText(m) }}</span>
          <button
            v-if="canAddress.includes(m.node)"
            :disabled="disabled"
            @click="emit('address', m.node)"
          >
            设置 Tailscale 地址
          </button>
        </div>
        <span class="badge" :data-tone="m.online ? 'ready' : 'neutral'">{{
          m.online ? "在线" : "未连接"
        }}</span>
        <button
          v-if="!scope.readOnly"
          class="manage"
          :aria-label="'管理 ' + m.name"
          :disabled="disabled"
          @click="open('manage', m)"
        >
          管理
        </button>
      </div>
    </template>

    <dialog
      v-if="mode"
      ref="panel"
      aria-labelledby="membership-title"
      @cancel="working && $event.preventDefault()"
      @close="
        mode = undefined;
        ticket = pasted = '';
      "
    >
      <div class="dialog-heading">
        <ShieldCheck />
        <h3 id="membership-title">{{ title[mode] }}</h3>
        <button aria-label="关闭" :disabled="working" @click="panel?.close()">
          <X />
        </button>
      </div>
      <template v-if="mode === 'create'">
        <p>
          从
          {{ scope.local.name }}
          创建工作室。所有成员都可以独立邀请和移出其他主机，包括这台创建工作室的主机。
        </p>
        <p>
          已有配对会保留。每台主机只需接受一次邀请，其他成员会自动同步名单。请勿在多台主机上分别创建工作室。
        </p>
      </template>
      <template v-if="mode === 'join'">
        <p>
          在任一成员的看板上点「邀请主机」。如果列表里找不到本机，把下面的身份码交给对方。
        </p>
        <div class="copy">
          <textarea
            readonly
            aria-label="本机身份码"
            :value="scope.code"
            @focus="($event.target as HTMLTextAreaElement).select()"
          /><button @click="copy(scope.code!)">
            <component :is="copied ? Check : Copy" />{{
              copied ? "已复制" : "复制身份码"
            }}
          </button>
        </div>
        <p>
          本机指纹 <code>{{ display(scope.local.fingerprint) }}</code>
        </p>
        <label
          >粘贴收到的专属邀请<textarea
            v-model="pasted"
            maxlength="262144"
            placeholder="LTW1.…"
            spellcheck="false"
          />
        </label>
      </template>
      <template v-if="mode === 'invite'">
        <p>选择要加入的主机，或粘贴对方在「加入工作室」中复制的身份码。</p>
        <div class="choices">
          <button
            v-for="c in scope.candidates"
            :key="c.node"
            class="person"
            :disabled="working"
            @click="select(c)"
          >
            <span class="symbol"><Monitor /></span>
            <span
              ><b>{{ c.name }}</b
              ><span class="caption">{{ display(c.fingerprint) }}</span></span
            >
            <span>选择</span>
          </button>
        </div>
        <label
          >主机身份码<textarea
            v-model="pasted"
            maxlength="2048"
            placeholder="LT1.…"
            spellcheck="false"
          />
        </label>
      </template>
      <template v-if="mode === 'review' && preview">
        <p>来自 {{ preview.by.name }} 的邀请，请与邀请方核对工作室指纹。</p>
        <div class="identity">
          工作室 <code>{{ display(preview.group.slice(0, 12)) }}</code>
        </div>
        <p>成员包括 {{ preview.members.map((c) => c.name).join("、") }}。</p>
      </template>
      <template
        v-if="
          subject && ['manage', 'confirm', 'remove', 'ticket'].includes(mode)
        "
      >
        <div class="identity">
          <b>{{ subject.name }}</b><code>{{
            display(subject.fingerprint)
          }}</code>
        </div>
        <p v-if="mode === 'confirm'">
          请核对对方「加入工作室」里的本机指纹。确认后即授予成员权限，对方仍需接受邀请。若已有配对，接受前连接会暂时中断。
        </p>
        <p v-if="mode === 'manage'">
          若对方还未加入，可重新获取专属邀请。已有成员无需重复加入。
        </p>
        <p v-if="mode === 'remove'">
          本机会立即断开与该主机的工作室连接。其他成员收到变更后停止共享，离线成员重连后同步。已有打印任务和副本保留。
        </p>
        <template v-if="mode === 'ticket'">
          <p>
            请在对方看板上查看邀请。若没有自动出现，请将专属邀请复制给对方，在「加入工作室」中粘贴。
          </p>
          <div class="copy">
            <textarea
              aria-label="专属邀请"
              readonly
              :value="ticket"
              @focus="($event.target as HTMLTextAreaElement).select()"
            /><button @click="copy(ticket)">
              <component :is="copied ? Check : Copy" />{{
                copied ? "已复制" : "复制邀请"
              }}
            </button>
          </div>
          <p>
            邀请文本仅限这台主机使用，15
            分钟内有效。过期后可以重新获取，授权持续至移出成员。
          </p>
        </template>
      </template>
      <p v-if="mode === 'review' || mode === 'confirm'">
        成员均可邀请和移出其他主机，查看现场画面、访问文件、同步副本、管理队列和操作设备。每次开印仍需本人确认打印板和耗材。
      </p>
      <p v-if="message" role="alert" class="error">{{ message }}</p>
      <p v-if="changed && mode !== 'ticket'" role="alert" class="error">
        成员名单已变化，请关闭后重新核对。
      </p>
      <footer>
        <button
          v-if="mode === 'ticket'"
          :disabled="working"
          @click="panel?.close()"
        >
          完成
        </button>
        <template v-else>
          <button
            v-if="mode !== 'manage'"
            class="muted"
            :disabled="working"
            @click="panel?.close()"
          >
            取消
          </button>
          <fieldset :disabled="working || disabled || changed">
            <button
              v-if="mode === 'create'"
              class="primary"
              @click="send('create', { fingerprint: scope.local.fingerprint })"
            >
              确认创建
            </button>
            <button
              v-if="mode === 'join'"
              class="primary"
              :disabled="!pasted.trim()"
              @click="send('preview', { code: pasted.trim() })"
            >
              核对邀请
            </button>
            <button
              v-if="mode === 'invite'"
              class="primary"
              :disabled="!pasted.trim()"
              @click="send('inspect', { code: pasted.trim() })"
            >
              核对身份
            </button>
            <button
              v-if="mode === 'confirm' && subject"
              class="primary"
              @click="
                send('invite', {
                  code: pasted.trim(),
                  fingerprint: subject.fingerprint,
                })
              "
            >
              确认邀请
            </button>
            <button
              v-if="mode === 'review' && preview"
              class="primary"
              @click="join"
            >
              确认加入
            </button>
            <template v-if="mode === 'manage' && subject">
              <button
                class="danger"
                @click="
                  mode = 'remove';
                  message = '';
                "
              >
                <UserMinus />移出工作室
              </button>
              <button
                class="primary"
                @click="
                  send('ticket', {
                    node: subject.node,
                    fingerprint: subject.fingerprint,
                  })
                "
              >
                获取邀请
              </button>
            </template>
            <button
              v-if="mode === 'remove' && subject"
              class="primary danger"
              @click="
                send('remove', {
                  node: subject.node,
                  fingerprint: subject.fingerprint,
                })
              "
            >
              确认移出
            </button>
          </fieldset>
        </template>
      </footer>
    </dialog>
  </div>
</template>
<style scoped>
.membership {
  margin-top: 14px;
  padding-top: 16px;
  border-top: 1px solid var(--hairline);
  font-size: 14px;
}
.heading,
.dialog-heading,
button,
footer,
.buttons,
fieldset,
.copy {
  display: flex;
  align-items: center;
  gap: 8px;
}
.heading,
.buttons,
fieldset {
  flex-wrap: wrap;
}
.buttons,
.dialog-heading button {
  margin-left: auto;
}
.heading > svg,
.dialog-heading > svg {
  width: 17px;
  color: var(--accent);
}
button {
  min-height: 34px;
  color: var(--accent);
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
}
button svg {
  width: 16px;
  height: 16px;
}
button.primary {
  padding: 7px 13px;
  color: var(--card);
  background: var(--accent);
  border-radius: 9px;
}
button.danger {
  color: var(--danger);
}
button.primary.danger {
  background: var(--danger);
  color: var(--card);
}
p,
.caption,
.muted,
.count,
.manage {
  color: var(--sub);
}
p {
  margin: 8px 0;
  font-size: 13px;
  line-height: 1.65;
}
p.error {
  color: var(--alert);
}
.count,
.caption {
  font-size: 12px;
}
.person {
  display: grid;
  align-items: center;
  grid-template-columns: auto minmax(0, 1fr) auto 38px;
  gap: 14px;
  padding: 12px 0;
  border-bottom: 1px solid var(--hairline);
}
.person:last-of-type {
  border: 0;
  padding-bottom: 0;
}
.symbol {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border-radius: 10px;
  color: var(--accent);
  background: var(--accent-soft);
}
.symbol svg {
  width: 20px;
  height: 20px;
}
.caption {
  display: block;
  margin-top: 2px;
}
dialog {
  width: min(450px, calc(100% - 28px));
  border: 1px solid var(--line);
  padding: 20px;
  border-radius: 16px;
  color: var(--ink);
  background: var(--card);
  box-shadow: 0 20px 60px #07132838;
}
dialog::backdrop {
  background: #07132855;
}
.dialog-heading h3 {
  font-size: 17px;
  margin: 0;
}
.dialog-heading button {
  min-width: 32px;
  justify-content: center;
}
footer {
  justify-content: flex-end;
  gap: 16px;
  margin-top: 18px;
}
fieldset {
  border: 0;
  margin: 0;
  padding: 0;
  justify-content: flex-end;
  gap: 16px;
}
label {
  display: grid;
  gap: 6px;
  margin-top: 16px;
  font-weight: 600;
  font-size: 13px;
}
textarea,
.identity {
  display: block;
  color: var(--ink);
  background: var(--panel);
  border: 1px solid var(--hairline);
  padding: 10px;
  border-radius: 10px;
  width: 100%;
  font-size: 13px;
  min-width: 0;
}
textarea {
  resize: vertical;
  font:
    12px/1.5 ui-monospace,
    monospace;
  word-break: break-all;
}
code {
  color: var(--accent);
  font:
    13px/1.6 ui-monospace,
    monospace;
  letter-spacing: 0.02em;
}
.identity {
  margin: 12px 0;
}
.identity b {
  display: block;
  margin-bottom: 4px;
}
p,
.caption,
b {
  overflow-wrap: anywhere;
}
.choices .person {
  text-align: left;
  width: 100%;
  white-space: normal;
  grid-template-columns: auto minmax(0, 1fr) auto;
}
.choices b {
  color: var(--ink);
}
.choices .caption {
  font-weight: 400;
}
@media (max-width: 580px) {
  .symbol {
    display: none;
  }
  .person,
  .choices .person {
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 6px;
  }
  .person .manage {
    grid-column: 2;
    grid-row: 1/3;
  }
  .person .badge {
    grid-column: 1;
    grid-row: 2;
    justify-self: start;
  }
  .buttons {
    gap: 12px;
  }
  fieldset {
    gap: 10px;
  }
}
</style>
