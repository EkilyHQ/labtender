<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { HardDrive, ShieldCheck, LoaderCircle } from "@lucide/vue";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { updatedAt } from "./studioHealth";
import { manager, ManagementDenied } from "./studioRequest";
import { useStudioReadiness } from "./studioReadiness";

type Member = {
  node: string;
  name: string;
  fingerprint: string;
  domain: string;
  voter: boolean;
  authorized: boolean;
  revision: number | null;
  caughtUp?: boolean;
};
type Profile = {
  name: string;
  physical: string;
  revision: number;
  rotation: boolean;
};
type Manifest = {
  type: "device" | "index" | "file";
  label: string;
  digest: string;
  complete: boolean;
  available: boolean;
  recovered: boolean;
  copies: number;
  domains: number;
  protected: boolean;
};
type Health = {
  enabled: boolean;
  ready: boolean;
  version: string;
  epoch: number;
  revision: number;
  domainRevision: number;
  majority: number;
  readinessKey?: string;
  quorumObserved?: boolean;
  localWrites?: boolean;
  placement?: {
    automatic: boolean;
    distinct: number;
    correlated: string[];
    pending: boolean;
  };
  continuity?: {
    stage: "initializing" | "awaiting-admission" | "single-voter" | "two-voters" | "replicated";
    voterLossBudget: number;
  };
  members: Member[];
  profiles: Profile[];
  unresolved: number;
  records: number;
  local: string;
  replicas: {
    listed: number;
    complete: number;
    present: number;
    checked: number;
    recovered: number;
    protected: number;
    verifiedAt?: number;
    verifiedRevision?: number;
  };
};
const props = defineProps<{ stale: boolean }>();
const health = ref<Health>();
const setup = ref("");
const rows = ref<Manifest[]>([]);
const showAll = ref(false);
const active = ref<"locations" | "voters" | "automatic" | "rotate" | "">("");
const current = ref<Profile>();
const domains = ref<Record<string, string>>({});
const voters = ref<string[]>([]);
const passcode = ref<HTMLInputElement>();
const message = ref("");
const busy = ref(false);
const disconnected = ref(false);
// An open form preserves the original profile and domain revisions
// for its submit guards. Track checked membership separately from them.
const checkedRevision = ref(0);
const { waiting, unavailable } = useStudioReadiness(
  () => health.value && {
    readinessKey: health.value.readinessKey,
    revision: checkedRevision.value,
  },
  () => health.value?.quorumObserved === false,
  refresh,
  (reason) => {
    discard();
    disconnected.value = true;
    if (!reason) void refresh();
  },
);
const staleView = computed(() => props.stale || disconnected.value || unavailable.value);
const canAudit = computed(() => !staleView.value && !busy.value && !active.value);
const needsQuorum = computed(() => waiting.value || health.value?.quorumObserved === false);
const disabled = computed(() => staleView.value || busy.value || needsQuorum.value);
const members = computed(
  () => health.value?.members.filter((m) => m.authorized) || [],
);
const visible = computed(() =>
  showAll.value
    ? rows.value
    : rows.value.filter((r) => !r.available || !r.protected || !r.recovered),
);
const rotating = computed(
  () => health.value?.profiles.filter((d) => d.rotation) || [],
);
const needed = computed(() => Math.min(3, members.value.length));
const base = "/manage/studio/";
const controller = new AbortController();
let timer: number;
let reading = false;
let generation = 0;
let again = false;
function discard() {
  generation++;
  setup.value = "";
  if (passcode.value) passcode.value.value = "";
  active.value = "";
  current.value = undefined;
  rows.value = [];
  health.value = undefined;
  checkedRevision.value = 0;
  domains.value = {};
  voters.value = [];
  message.value = "";
}
async function refresh() {
  if (busy.value || controller.signal.aborted) return;
  if (reading) {
    again = true;
    return;
  }
  const stamp = generation;
  reading = true;
  try {
    const next = await manager<Health>(base + "health", controller.signal);
    if (stamp !== generation || busy.value || controller.signal.aborted) return;
    if (!next.ready) {
      discard();
      if (next.enabled && next.continuity?.stage === "initializing") {
        setup.value = "正在建立首份共享记录。请保持创建工作室的主机在线。";
      } else if (next.enabled && next.continuity?.stage === "awaiting-admission") {
        setup.value = "正在等待共享授权记录。请让原投票成员恢复连接，暂勿清除本机数据。";
      }
      return;
    }
    if (
      active.value &&
      health.value?.version === next.version &&
      health.value?.epoch === next.epoch &&
      health.value?.readinessKey === next.readinessKey
    ) {
      health.value.quorumObserved = next.quorumObserved;
      checkedRevision.value = next.revision;
      disconnected.value = false;
      return;
    }
    if (active.value) discard();
    const readingAt = generation;
    const index = await manager<Manifest[]>(
      base + "replicas",
      controller.signal,
    );
    if (readingAt !== generation || active.value || busy.value || controller.signal.aborted) return;
    setup.value = "";
    checkedRevision.value = next.revision;
    health.value = next;
    rows.value = index;
    disconnected.value = false;
  } catch (error) {
    if (stamp !== generation || controller.signal.aborted) return;
    if (error instanceof ManagementDenied) discard();
    disconnected.value = true;
  } finally {
    reading = false;
    if (again) {
      again = false;
      void refresh();
    }
  }
}
onMounted(() => {
  void refresh();
  timer = window.setInterval(refresh, 12000);
});
onBeforeUnmount(() => {
  if (passcode.value) passcode.value.value = "";
  clearInterval(timer);
  controller.abort();
});
function edit(mode: typeof active.value, profile?: Profile) {
  active.value = mode;
  message.value = "";
  current.value = profile;
  const eligible = members.value;
  domains.value = Object.fromEntries(eligible.map((m) => [m.node, m.domain]));
  voters.value = eligible.filter((m) => m.voter).map((m) => m.node);
}
async function apply(verify = false) {
  const state = health.value;
  if (!state || (verify ? !canAudit.value : disabled.value)) return;
  const stamp = ++generation;
  const scope = { epoch: state.epoch, version: state.version };
  busy.value = true;
  message.value = "";
  try {
    if (verify) {
      await manager(base + "audit", controller.signal, { verify: true });
    } else if (active.value === "rotate" && current.value && passcode.value) {
      const { physical, revision } = current.value;
      const credentials = { physical, revision, code: passcode.value.value };
      passcode.value.value = "";
      try {
        await manager(base + "rotate", controller.signal, credentials);
      } finally {
        credentials.code = "";
      }
    } else if (active.value === "locations") {
      await manager(base + "domains", controller.signal, {
        ...scope,
        revision: state.domainRevision,
        domains: domains.value,
      });
    } else if (active.value === "automatic") {
      await manager(base + "voters", controller.signal, {
        ...scope,
        automatic: true,
      });
    } else if (active.value === "voters") {
      await manager(base + "voters", controller.signal, {
        ...scope,
        nodes: voters.value,
      });
    }
    if (stamp === generation) edit("");
  } catch (error) {
    if (stamp !== generation) return;
    if (error instanceof ManagementDenied) discard();
    else message.value = (error as Error).message;
  } finally {
    busy.value = false;
    await refresh();
  }
}
const typeLabels = { device: "设备", index: "记录", file: "原件" };
</script>

<template>
  <p v-if="setup" class="note mt-5">{{ setup }}</p>
  <div
    v-if="health?.ready"
    class="protection mt-5 pt-5 border-t border-hairline"
  >
    <div class="flex flex-wrap items-center justify-between gap-3">
      <h3><ShieldCheck />工作室副本</h3>
      <Button
        size="sm"
        variant="outline"
        :disabled="!canAudit"
        @click="apply(true)"
      >
        <LoaderCircle v-if="busy && !active" class="animate-spin" />独立核验本机
      </Button>
    </div>
    <p class="note" v-if="staleView" role="status">上次核验结果，当前只读</p>
    <p class="notice" v-else-if="needsQuorum" role="status">
      正在等待其他主机确认，暂时无法调整队列和共享权限。<template v-if="!active">仍可核验本机副本。</template>
    </p>
    <p v-if="health.continuity?.stage === 'single-voter'" class="note">
      目前只有一台投票主机。请让另外两台受信主机完成共享，避免原机离线后无法调整队列。
    </p>
    <p v-else-if="health.continuity?.stage === 'two-voters'" class="note">
      目前需要两台投票主机同时在线才能调整队列。加入第三台投票主机后，任意两台即可继续。
    </p>
    <div class="numbers">
      <div
        v-for="[label, count] in [
          ['已列入清单', health.replicas.listed],
          ['内容已保存', health.replicas.present],
          ['可解锁', health.replicas.checked],
          ['独立读取通过', health.replicas.recovered],
          ['跨故障域保护', health.replicas.protected],
        ]"
        :key="label"
      >
        <span class="note">{{ label }}</span><b>{{ count }}</b>
      </div>
    </div>
    <p class="note">
      当前修订 {{ health.revision }} · 最近完整修订
      {{ health.replicas.complete || "待核验" }}
      <template v-if="health.replicas.verifiedAt">
        · 独立读取修订 {{ health.replicas.verifiedRevision }}，{{
          updatedAt(health.replicas.verifiedAt)
        }}
      </template>
    </p>
    <p v-if="health.unresolved" class="notice">
      {{ health.unresolved }} 台设备有未决操作。请在任务中心核对，系统不会重发。
    </p>
    <div class="rotation" v-if="rotating.length">
      <p>
        成员已移出。请先在设备上更换访问码，再在这里核验新码。完成前暂停接管。
      </p>
      <div
        v-for="profile in rotating"
        :key="profile.physical"
        class="flex flex-wrap gap-3 items-center justify-between"
      >
        <b>{{ profile.name }}</b>
        <Button
          variant="outline"
          size="sm"
          :disabled="disabled || !!active"
          @click="edit('rotate', profile)"
          >核验新码</Button
        >
      </div>
      <form v-if="active === 'rotate' && current" @submit.prevent="apply()">
        <label :for="'studio-new-code'">{{ current.name }} 的新访问码</label>
        <input
          id="studio-new-code"
          ref="passcode"
          type="password"
          required
          minlength="8"
          maxlength="8"
          autocomplete="new-password"
          autocapitalize="off"
          spellcheck="false"
          :disabled="disabled"
        />
        <div class="actions">
          <Button
            type="button"
            variant="ghost"
            :disabled="busy"
            @click="edit('')"
            >取消</Button
          >
          <Button :disabled="disabled" type="submit">核验并更新</Button>
        </div>
      </form>
    </div>
    <details class="my-3">
      <summary>查看副本清单和缺口</summary>
      <p class="note">
        独立核验只从本机存储重新读取授权记录、设备档案与原件，检查签名和完整摘要。常驻消息服务单独授权。
      </p>
      <label class="flex items-center gap-2 py-2"
        ><input type="checkbox" v-model="showAll" />显示全部</label
      >
      <p v-if="!visible.length" class="note">当前清单已核验，没有发现缺口。</p>
      <div v-for="r in visible" :key="r.type + r.digest" class="line">
        <div class="min-w-0">
          <b>{{ typeLabels[r.type] }} · {{ r.label }}</b>
          <code class="block text-2xs text-muted-foreground">{{
            r.digest
          }}</code>
        </div>
        <div>
          <span>{{
            !r.complete
              ? "缺少内容"
              : !r.available
                ? "待解锁"
                : r.recovered
                  ? "独立读取通过"
                  : "待独立核验"
          }}</span>
          <span class="note block"
            >{{ r.copies }} 份 · {{ r.domains }} 个已确认故障域</span
          >
        </div>
      </div>
    </details>
    <h3 class="mt-5"><HardDrive />同步与执行权限</h3>
    <p v-if="health.localWrites" class="note">
      {{ health.placement?.automatic ? "按故障域自动选择投票成员" : "已手动指定投票成员" }}。
      队列顺序、设备操作和授权变更至少需要 {{ health.majority }} 票。常驻服务沿用这份名单，单独确认收发权。
      历史记录、耗材读数、草稿和计算任务可以先保存在本机。
    </p>
    <p v-else class="note">
      当前操作至少需要 {{ health.majority }} 票。成员升级完成并开启共享后，工作室将统一选择投票成员。
    </p>
    <p v-if="health.placement?.pending" class="note">
      正在核对备用成员，交接前继续使用现有名单。
    </p>
    <p v-else-if="health.localWrites && health.placement && health.placement.distinct < needed" class="note">
      部分投票成员可能共用网络或电源。可以在下方标注实际故障域，帮助工作室分散风险。
    </p>
    <div v-for="m in health.members" :key="m.node" class="line">
      <label class="min-w-0 flex items-center gap-2">
        <input
          v-if="active === 'voters' && m.authorized"
          type="checkbox"
          :value="m.node"
          v-model="voters"
          :disabled="disabled"
        />
        <span
          ><b>{{ m.name }}</b
          >{{ m.node === health.local ? " · 本机" : "" }}
          <span class="note block"
            >{{ m.fingerprint }} ·
            {{
              m.voter ? "投票成员" : m.authorized ? "共享成员" : "未授权共享"
            }}</span
          >
        </span>
      </label>
      <Input
        v-if="active === 'locations' && m.authorized"
        v-model="domains[m.node]"
        :disabled="disabled"
        :aria-label="m.name + '的故障域'"
        maxlength="48"
        placeholder="尚未指定"
      />
      <span v-else class="note">
        {{ m.authorized ? m.domain || (health.placement?.correlated.includes(m.node) ? "可能共用网络" : "故障域未指定") : "—" }}
        <span class="block">{{
          m.revision == null ? "暂无新记录" : health.localWrites && m.caughtUp === false ? "等待同步" : "修订 " + m.revision
        }}</span>
      </span>
    </div>
    <div class="actions" v-if="!active">
      <Button
        variant="outline"
        size="sm"
        :disabled="disabled"
        @click="edit('locations')"
        >划分故障域</Button
      >
      <Button
        v-if="health.localWrites && !health.placement?.automatic"
        variant="outline"
        size="sm"
        :disabled="disabled"
        @click="edit('automatic')"
        >恢复自动选择</Button
      >
      <Button
        variant="outline"
        size="sm"
        :disabled="disabled || members.length <= 3"
        @click="edit('voters')"
        >更改投票成员</Button
      >
    </div>
    <template v-if="active === 'locations' || active === 'voters' || active === 'automatic'">
      <p class="note" v-if="active === 'locations'">
        共用电源、存储或网络出口的主机请填写相同名称。未指定的主机不计入独立保护。
      </p>
      <p v-else-if="active === 'automatic'" class="note">
        工作室会根据已标注的故障域、实际连接和副本状态选择投票成员。交接时仍需新旧两组分别过半。
      </p>
      <p class="note" v-else>
        手动指定后将暂停自动选择。请选择 {{ needed }} 台尽量独立的主机，更换时须同时获得新旧两组的多数票。
      </p>
      <div class="actions">
        <Button variant="ghost" size="sm" :disabled="busy" @click="edit('')"
          >取消</Button
        >
        <Button
          size="sm"
          :disabled="
            disabled || (active === 'voters' && voters.length !== needed)
          "
          @click="apply()"
        >
          {{ active === "voters" ? "确认更改投票成员" : active === "automatic" ? "确认恢复自动选择" : "保存故障域" }}
        </Button>
      </div>
    </template>
    <p v-if="message" role="alert" class="notice">{{ message }}</p>
  </div>
</template>

<style scoped>
h3 {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  font-weight: 600;
}
h3 svg {
  width: 1rem;
  height: 1rem;
  color: var(--accent-foreground);
}
.numbers {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(105px, 1fr));
  gap: 0.75rem;
  margin: 0.9rem 0 0.6rem;
}
.numbers b {
  display: block;
  font-size: 1.4rem;
  font-variant-numeric: tabular-nums;
}
.note {
  color: var(--muted-foreground);
  font-size: 0.76rem;
  line-height: 1.65;
}
p {
  margin-top: 0.5rem;
}
summary {
  cursor: pointer;
  font-weight: 550;
}
.line {
  display: grid;
  grid-template-columns: minmax(0, 1.65fr) minmax(0, 1fr);
  gap: 0.75rem;
  align-items: center;
  border-bottom: 1px solid var(--hairline);
  padding: 0.7rem 0;
  overflow-wrap: anywhere;
}
.rotation,
.notice {
  margin-top: 1rem;
  padding: 0.9rem;
  background: var(--muted);
  border-radius: 0.7rem;
}
.rotation {
  display: grid;
  gap: 0.65rem;
}
.actions {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
  justify-content: flex-end;
  margin-top: 0.8rem;
}
input[type="password"] {
  display: block;
  border: 1px solid var(--border);
  background: var(--background);
  border-radius: 0.45rem;
  padding: 0.5rem;
  margin-top: 0.4rem;
  max-width: 100%;
}
</style>
