<script setup lang="ts">
import { computed, ref, onUnmounted } from "vue";
import { Radio, X, Send } from "@lucide/vue";
import { Button } from "@/components/ui/button";
const modal = ref<HTMLDialogElement>(),
  state = ref<any>(),
  secret = ref(""),
  problem = ref(""),
  busy = ref(false),
  daily = ref(false),
  code = ref(""),
  incoming = ref(false),
  outgoing = ref(true);
const channels: Record<string, string> = {
  studio: "工作室",
  events: "设备动态",
  board: "公告板",
};
function serviceStatus(data: any) {
  if (data.phase === "changing") return "暂停收发，正在交接投票权";
  if (!data.enabled) return "未启用";
  if (data.phase === "quorum") return "本机暂未收到足够确认";
  if (data.phase === "unreachable") return "暂未检测到可连接 Telegram 的主机";
  if (data.phase === "handoff") return "正在交接";
  if (!data.owner) return "正在确认接管主机";
  const name = data.members.find((m: any) => m.key === data.owner)?.name;
  return name ? "运行中 · " + name : "运行中";
}
const candidates = ref<Record<string, { selected: boolean; priority: number }>>(
  {},
);
const voters = ref<string[]>([]);
const electorate = computed(() =>
  (state.value?.members ?? []).filter((m: any) => voters.value.includes(m.key)),
);
const quorum = computed(() => Math.floor(electorate.value.length / 2) + 1);
const eligibleChange = computed(() => {
  const data = state.value;
  if (!data?.canChange || electorate.value.length < 3) return false;
  const ready = data.members.filter((m: any) => m.voterReady && m.voter);
  return (
    ready.length >= data.quorum &&
    electorate.value.filter((m: any) => m.voterReady).length >= quorum.value &&
    (data.voters !== electorate.value.length ||
      electorate.value.some((m: any) => !m.voter))
  );
});
function changeVoters() {
  if (!eligibleChange.value) return;
  const names = electorate.value.map((m: any) => m.name).join("、");
  if (
    window.confirm(
      "将常驻消息服务的投票成员改为 " +
        names +
        "，至少需要 " +
        quorum.value +
        " 票。交接期间暂停收发，等待旧票过期并核对绑定和回执。两份名单都得到过半确认后生效。确认更改？",
    )
  )
    request("voters", {
      version: state.value.version,
      voters: electorate.value.map((m: any) => m.key).sort(),
      confirm: true,
    });
}
let timer: number | undefined,
  generation = 0;
function clear() {
  generation++;
  window.clearInterval(timer);
  secret.value = code.value = problem.value = "";
  busy.value = false;
  state.value = null;
  candidates.value = {};
  voters.value = [];
  incoming.value = false;
  outgoing.value = true;
}
onUnmounted(clear);
function open() {
  modal.value?.showModal();
  request();
  timer = window.setInterval(() => request(), 4000);
}
async function request(action = "", body: Record<string, unknown> = {}) {
  if (busy.value) return;
  const id = generation;
  busy.value = true;
  try {
    if (action) {
      const res = await fetch("/manage/resident", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Labtender": "manage",
        },
        body: JSON.stringify({ action, ...body }),
      });
      if (id !== generation) return;
      if (!res.ok) {
        if (action === "voters" && [400, 409].includes(res.status)) {
          problem.value = (await res.json()).detail;
          return;
        }
        throw Error();
      }
      const data = await res.json();
      if (id !== generation) return;
      code.value = data.code ? "/bind " + data.code : "";
      if (action === "configure") secret.value = "";
      problem.value = "";
    }
    const result = await fetch("/manage/resident", { cache: "no-store" });
    if (!result.ok) throw Error();
    const data = await result.json();
    if (id !== generation) return;
    if (!state.value) daily.value = data.daily;
    if (!state.value || state.value.version !== data.version)
      voters.value = data.members
        .filter((m: any) => m.voter)
        .map((m: any) => m.key);
    for (const m of data.members)
      candidates.value[m.key] ??= {
        selected: m.priority != null,
        priority: m.priority ?? 50,
      };
    if (data.binding) code.value = "";
    state.value = data;
    if (problem.value === "读取失败，正在重试") problem.value = "";
  } catch {
    if (id === generation)
      problem.value = action
        ? "操作未确认，请核对配置和服务状态"
        : "读取失败，正在重试";
  } finally {
    if (id === generation) busy.value = false;
  }
}
function configure() {
  const priority = Object.fromEntries(
    state.value.members
      .filter((m: any) => candidates.value[m.key].selected)
      .map((m: any) => [m.key, candidates.value[m.key].priority]),
  );
  if (!Object.keys(priority).length) {
    problem.value = "请至少选择一台候选主机";
    return;
  }
  request("configure", {
    priority,
    daily: daily.value,
    token: secret.value.trim(),
  });
}
function confirmAction(action: string, body = {}) {
  if (
    window.confirm(
      action === "retry"
        ? "对方可能已收到，继续补发可能重复。确认补发？"
        : "确认停止工作室 Bot？",
    )
  )
    request(action, body);
}
</script>
<template>
  <Button size="sm" variant="outline" @click="open"
    ><Radio class="size-4" />常驻服务</Button
  >
  <dialog
    ref="modal"
    class="resident"
    @close="clear"
    @click.self="modal?.close()"
  >
    <header class="flex items-center justify-between border-b p-4">
      <strong>工作室常驻服务</strong
      ><Button
        variant="ghost"
        size="icon"
        aria-label="关闭"
        @click="modal?.close()"
        ><X
      /></Button>
    </header>
    <div class="grid gap-5 p-5 text-sm">
      <p v-if="problem" role="alert" class="text-destructive">{{ problem }}</p>
      <template v-if="state">
        <section class="rounded-xl bg-muted p-4 flex gap-3 items-center">
          <Send
            class="bg-primary text-primary-foreground p-2 size-10 rounded-xl shrink-0"
          />
          <div>
            <strong>Telegram Bot</strong>
            <p>{{ serviceStatus(state) }}</p>
            <small v-if="state.enabled" class="text-muted-foreground">
              <template v-if="state.ballots == null">
                需要 {{ state.quorum }} 票确认
              </template>
              <template v-else-if="state.ballots === state.votes">
                本机收到 {{ state.votes }} 票，需 {{ state.quorum }} 票
              </template>
              <template v-else>
                共 {{ state.ballots }} 票 · 最高 {{ state.votes }} 票，需
                {{ state.quorum }} 票
              </template>
            </small>
            <p
              v-if="state.phase === 'quorum'"
              class="mt-1 text-xs text-muted-foreground"
            >
              服务可能仍在其他主机运行。
            </p>
          </div>
        </section>
        <p v-if="state.error" class="text-destructive">{{ state.error }}</p>
        <section v-if="state.changing" class="grid gap-2">
          <strong>交接投票权</strong>
          <p>
            正在等待旧票和在途请求过期，并核对群组绑定与发送回执。请保持两份名单各自过半的成员在线。
          </p>
        </section>
        <p v-else-if="state.studioVoters" class="text-muted-foreground">
          投票成员跟随工作室。只有下方获授权的候选主机可以收发消息。
        </p>
        <details v-else-if="state.canChange">
          <summary class="text-primary cursor-pointer">调整投票成员</summary>
          <div class="grid gap-3 pt-3">
            <p>
              选择至少三名成员。确认后暂停收发，保留当前候选主机、群组绑定和回执。
            </p>
            <label
              v-for="m in state.members"
              :key="m.key"
              class="flex gap-2 items-center"
            >
              <input type="checkbox" v-model="voters" :value="m.key" />
              <span class="flex-1">{{ m.name }}</span>
              <small v-if="m.voter">现有成员</small>
              <small v-if="!m.voterReady" class="text-muted-foreground"
                >待上线或升级</small
              >
            </label>
            <small
              >原名单需 {{ state.quorum }} 票，新名单需
              {{ quorum }} 票。只有两边均有足够成员就绪时才能交接。</small
            >
            <Button
              variant="outline"
              size="sm"
              :disabled="busy || !eligibleChange"
              @click="changeVoters"
              >核对新名单</Button
            >
          </div>
        </details>
        <form
          v-if="!state.changing"
          class="grid gap-3"
          @submit.prevent="configure"
        >
          <strong>授权候选主机</strong>
          <div class="candidate text-muted-foreground">
            <span>主机</span><span>Mesh</span><span>Telegram</span
            ><span>优先级</span>
          </div>
          <label
            v-for="m in state.members"
            :key="m.key"
            class="candidate border-b pb-2"
          >
            <span
              ><input type="checkbox" v-model="candidates[m.key]!.selected" />
              {{ m.name }} {{ m.voter ? "" : "（无投票权）" }}</span
            >
            <span>{{ m.online ? "在线" : "离线" }}</span>
            <span
              :class="
                m.reachable
                  ? 'text-emerald-600'
                  : m.failures
                    ? 'text-destructive'
                    : ''
              "
              >{{
                m.priority == null
                  ? "—"
                  : m.failures
                    ? "失败 ×" + m.failures
                    : m.reachable
                      ? "可达"
                      : "待检测"
              }}</span
            >
            <input
              type="number"
              min="0"
              max="100"
              required
              :aria-label="m.name + '优先级'"
              :disabled="!candidates[m.key]!.selected"
              v-model.number="candidates[m.key]!.priority"
            />
          </label>
          <small
            >数字越大越优先。无法取得多数确认时，暂停收发并保留回执。</small
          >
          <details :open="!state.enabled">
            <summary class="text-primary cursor-pointer">
              配置 Bot 与授权
            </summary>
            <div class="grid gap-3 pt-3">
              <label
                ><input type="checkbox" v-model="daily" />
                通过公告板发送每日战报</label
              >
              <input
                type="password"
                placeholder="Bot Token"
                autocomplete="off"
                v-model="secret"
                :required="!state.enabled"
              />
              <small
                >每次更新授权需重新输入 Token。仅向勾选的主机加密分发。</small
              >
              <Button type="submit" :disabled="busy || !secret"
                >保存并启用</Button
              >
            </div>
          </details>
        </form>
        <template v-if="state.enabled">
          <template v-if="!state.changing">
            <strong>频道与群组话题</strong>
            <div
              v-for="(title, key) in channels"
              :key="key"
              class="flex items-center gap-2"
            >
              <span>{{ title }}</span><small class="flex-1"
                >{{ state.routes[key]?.title || "未绑定" }}
                {{ state.routes[key]?.dest.message_thread_id || "" }}</small
              >
              <Button
                size="sm"
                variant="outline"
                :disabled="busy"
                @click="
                  request(state.routes[key] ? 'unlink' : 'code', {
                    channel: key,
                  })
                "
                >{{ state.routes[key] ? "解绑" : "绑定" }}</Button
              >
            </div>
            <p v-if="code">
              10 分钟内在目标群组或话题发送
              <code>{{ code }}</code>，然后回到这里确认。
            </p>
            <section
              v-if="state.binding"
              class="grid gap-2 rounded-xl bg-muted p-3"
            >
              <strong
                >{{ channels[state.binding.channel] }} ·
                {{ state.binding.title }}</strong
              >
              <p>
                群组 {{ state.binding.dest.chat_id }} · 话题
                {{ state.binding.dest.message_thread_id || "默认" }}
              </p>
              <label v-if="state.binding.channel === 'studio'"
                ><input v-model="incoming" type="checkbox" />
                接收群组图文</label
              >
              <label
                ><input v-model="outgoing" type="checkbox" />
                向群组发送此频道的新消息</label
              >
              <Button
                :disabled="
                  busy ||
                  (!outgoing &&
                    !(incoming && state.binding.channel === 'studio'))
                "
                @click="
                  request('confirm', {
                    incoming,
                    outgoing,
                    binding: state.binding,
                  })
                "
                >确认绑定</Button
              >
            </section>
            <small>仅工作室频道支持双向图文。群组消息无法控制设备。</small>
            <Button
              v-for="key in state.uncertain"
              :key="key"
              variant="outline"
              @click="confirmAction('retry', { key })"
              >回执未知 · {{ key.slice(-8) }} · 手动补发</Button
            >
          </template>
          <Button
            variant="outline"
            class="text-destructive"
            @click="confirmAction('stop')"
            >停止服务</Button
          >
        </template>
      </template>
      <p v-else-if="!problem">正在读取服务状态…</p>
    </div>
  </dialog>
</template>
<style scoped>
.resident .grid {
  grid-template-columns: minmax(0, 1fr);
}
.resident * {
  min-width: 0;
}
.resident {
  padding: 0;
  box-shadow: none;
  margin: auto;
  width: min(560px, 94vw);
  max-height: 90dvh;
  border-radius: 20px;
  background: var(--card);
  color: var(--foreground);
  overflow-wrap: anywhere;
}
.resident::backdrop {
  background: #14213d66;
  backdrop-filter: blur(4px);
}
.candidate {
  display: grid;
  align-items: center;
  grid-template-columns: minmax(0, 1fr) 14% 24% 19%;
  gap: 4px;
  font-size: 13px;
}
input:not([type="checkbox"]) {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 6px;
  min-width: 0;
  width: 100%;
}
input:disabled {
  opacity: 0.4;
}
small {
  font-size: 12px;
  color: var(--muted-foreground);
}
</style>
