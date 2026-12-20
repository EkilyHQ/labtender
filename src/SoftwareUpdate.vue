<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import {
  ArrowDownToLine,
  ChevronRight,
  RefreshCw,
  PackageCheck,
} from "lucide-vue-next";

const props = defineProps<{
  summary?: boolean;
  base?: string;
  host?: string;
}>();
const label = props.host || "本机";
const receiptKey = "labtender:update:" + props.base;
const receipt = ref("");
function record(id: string) {
  try {
    if (id) sessionStorage.setItem(receiptKey, id);
    else sessionStorage.removeItem(receiptKey);
  } catch {
    /* storage may be disabled */
  }
  receipt.value = id;
}
if (props.base) {
  try {
    receipt.value = sessionStorage.getItem(receiptKey) || "";
  } catch {}
}
const result = ref("");
type Status = {
  current: string;
  linuxDependencies?: boolean;
  source?: "auto" | "github" | "ghfast" | "ghproxy";
  supported: boolean;
  auto: boolean;
  checked: number;
  latest: { version: string; notes: string; size: number } | null;
  phase:
    "available" | "checking" | "waiting" | "preparing" | "switching" | "idle";
  failed: boolean;
  reason: string;
  error: string;
};
const status = ref<Status>();
const error = ref("");
const pending = ref(false);
const checking = computed(
  () => status.value?.phase === "checking" || pending.value,
);
const queued = computed(() =>
  ["waiting", "preparing", "switching"].includes(status.value?.phase || ""),
);
const detail = computed(() => {
  const s = status.value;
  if (!s) return "";
  if (!s.supported) return "请先使用正式安装包启用更新服务";
  if (s.phase === "waiting")
    return (s.reason || "正在确认设备空闲") + "，空闲后自动继续";
  if (s.phase === "preparing")
    return "正在核验安装包并准备更新，切换前会再次检查设备";
  if (s.phase === "switching") return "等待" + label + "重新连接";
  if (s.phase === "checking") return "正在检查 GitHub Releases…";
  if (s.failed) return "上次更新未完成，仍在运行 v" + s.current;
  if (s.latest)
    return (
      "当前 v" +
      s.current +
      " · " +
      (s.latest.size / 1048576).toFixed(1) +
      " MiB · 空闲后重启" +
      label +
      "看板"
    );
  if (!s.checked) return "每天自动检查官方发行版";
  return (
    (s.error ? "上次检查" : "已是最新版本 · ") +
    new Date(s.checked * 1000).toLocaleString("zh-CN", {
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    })
  );
});
let timer: number;
let active: AbortController | undefined;
let disposed = false;
async function changeSource(event: Event) {
  const el = event.target as HTMLSelectElement;
  const source = el.value;
  el.value = status.value?.source || "github";
  await request("source", source);
}
async function request(
  action?: "check" | "configure" | "install" | "cancel" | "source",
  source?: string,
) {
  if (disposed || pending.value) return;
  clearTimeout(timer);
  active?.abort();
  const current = (active = new AbortController());
  pending.value = !!action;
  const s = status.value;
  if (props.base && action === "install") {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    record(Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join(""));
    result.value = "";
  }
  const body =
    action === "install"
      ? {
          action,
          version: s?.latest?.version,
          operation: props.base ? receipt.value : undefined,
        }
      : action === "configure"
        ? { action, auto: !s?.auto }
        : action === "source"
          ? { action, source }
          : { action };
  try {
    const r = await fetch((props.base || "/manage/") + "software", {
      signal: current.signal,
      ...(action
        ? {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-Labtender": "manage",
            },
            body: JSON.stringify(body),
          }
        : {}),
    });
    if (!r.ok) {
      if (
        action === "install" &&
        props.base &&
        [400, 403, 409].includes(r.status)
      )
        record("");
      throw Error();
    }
    const next = await r.json();
    if (typeof next.current !== "string") throw Error();
    if (active !== current) return;
    if (!action && props.base && receipt.value) {
      const op = next.operations?.find(
        (o: { id: string }) => o.id === receipt.value,
      );
      if (!op) result.value = "更新结果待核实，请检查目标主机或通过 SSH 核对。";
      else if (next.current === op.version) {
        result.value = label + " 已运行 v" + op.version;
        record("");
      } else if (["available", "idle"].includes(next.phase)) {
        result.value = "更新未完成，当前版本 v" + next.current;
        record("");
      }
    }
    status.value = next;
    error.value = "";
  } catch {
    if (active === current && receipt.value)
      error.value = "更新结果待核实，等待" + label + "重新连接。";
    else if (active === current)
      error.value =
        action === "source"
          ? "未能确认下载源变更，请稍后重试"
          : queued.value
            ? "正在重新连接" + label + "看板…"
            : "未能读取更新状态，请稍后再试";
  } finally {
    if (active === current && !disposed) {
      pending.value = false;
      timer = window.setTimeout(
        () => request(),
        queued.value || checking.value || error.value ? 4000 : 60000,
      );
    }
  }
}
onMounted(() => request());
onBeforeUnmount(() => {
  disposed = true;
  clearTimeout(timer);
  active?.abort();
});
</script>

<template>
  <section
    v-if="status && (!summary || status.latest)"
    class="software"
    :class="{ banner: summary }"
    aria-label="程序更新"
  >
    <div class="release">
      <div class="mark">
        <ArrowDownToLine v-if="status.latest" /><PackageCheck v-else />
      </div>
      <div class="copy">
        <strong>{{
          status.latest
            ? "Labtender v" + status.latest.version + " 可更新"
            : "程序更新"
        }}</strong>
        <p aria-live="polite">{{ detail }}</p>
      </div>
      <div v-if="status.supported" class="buttons">
        <button
          v-if="!summary && !queued"
          class="secondary"
          :disabled="checking"
          @click="request('check')"
        >
          <RefreshCw :class="{ spin: checking }" />检查更新
        </button>
        <button
          v-if="queued"
          class="secondary"
          :disabled="pending || status.phase === 'switching'"
          @click="request('cancel')"
        >
          {{ status.phase === "switching" ? "切换中" : "取消更新" }}
        </button>
        <button
          v-else-if="status.latest"
          class="install"
          :disabled="checking || !!receipt"
          @click="request('install')"
        >
          {{ status.failed ? "重试更新" : "更新" + label }}
        </button>
      </div>
    </div>
    <p v-if="result" role="status">
      {{ result }}
      <button v-if="receipt" @click="request()">重新核对</button>
      <button
        v-if="receipt"
        @click="
          record('');
          result = '';
        "
      >
        已人工核实
      </button>
    </p>
    <p v-if="error || status.error" class="problem" role="status">
      {{ error || status.error }}
    </p>
    <details v-if="status.latest" :key="status.latest.version" :open="!summary">
      <summary><ChevronRight />更新内容</summary>
      <p class="notes">{{ status.latest.notes || "此版本未提供更新说明。" }}</p>
    </details>
    <div v-if="!summary && status.supported" class="preference">
      <div>
        <strong id="update-label">空闲时自动更新</strong>
        <p>
          每天检查官方版本。{{
            status.auto
              ? "打印、传输和待确认任务结束后再安装。"
              : "目前只提醒，手动选择何时安装。"
          }}
        </p>
      </div>
      <button
        class="toggle"
        role="switch"
        aria-labelledby="update-label"
        :aria-checked="status.auto"
        :disabled="checking || status.phase === 'switching'"
        @click="request('configure')"
      ></button>
    </div>
    <div
      v-if="!summary && status.supported && status.source"
      class="preference source"
    >
      <label for="source"><strong>下载源</strong></label>
      <select
        id="source"
        :value="status.source"
        @change="changeSource"
        :disabled="checking || queued"
        aria-describedby="scope"
      >
        <option value="auto">自动选择</option>
        <option value="github">官方直连</option>
        <option value="ghfast">国内加速 · GH Fast</option>
        <option value="ghproxy">国内加速 · GH-Proxy</option>
      </select>
      <p id="scope">
        <template v-if="status.source === 'auto'"
          >依次尝试 GH Fast、GH-Proxy 和 GitHub。</template
        >
        <template v-else-if="status.source === 'github'"
          >安装包从 GitHub 直连下载。</template
        >
        <template v-else
          >加速源仅下载公开安装包，失败时回退到 GitHub。</template
        >
        <template v-if="status.linuxDependencies"
          >{{
            status.source === "github"
              ? "Python 依赖从 PyPI 官方下载。"
              : "Python 依赖优先使用清华镜像，失败时回退到 PyPI。"
          }}仅影响 Labtender，依赖按 SHA-256 校验。</template
        >
        版本和安装包校验值始终从 GitHub 官方获取。
      </p>
    </div>
  </section>
  <p v-else-if="!summary && error" class="problem" role="status">{{ error }}</p>
</template>

<style scoped>
.software {
  border: 1px solid var(--line);
  border-radius: 16px;
  min-width: 0;
  background: var(--card);
  padding: 16px;
  margin-bottom: 18px;
  color: var(--ink);
  font-size: 14px;
}
.software.banner {
  border-color: color-mix(in srgb, var(--accent) 20%, var(--line));
  box-shadow: var(--elevation);
  padding: 16px 20px;
}
.release,
.buttons,
.preference,
summary,
.buttons button,
.mark {
  display: flex;
  align-items: center;
}
.release,
.preference {
  gap: 12px;
}
.release {
  flex-wrap: wrap;
}
.mark {
  background: var(--accent-soft);
  color: var(--accent);
  justify-content: center;
  width: 38px;
  height: 38px;
  border-radius: 12px;
}
.mark svg {
  width: 21px;
  height: 21px;
}
.copy {
  flex: 1 1 168px;
  min-width: 0;
  overflow-wrap: anywhere;
}
strong {
  font-weight: 650;
}
p {
  color: var(--sub);
  font-size: 13px;
  margin: 4px 0 0;
  line-height: 1.55;
}
.problem {
  color: var(--alert);
  margin-top: 10px;
}
.buttons {
  gap: 8px;
  margin-left: auto;
  flex-wrap: wrap;
}
.buttons button {
  gap: 6px;
  border-radius: 10px;
  padding: 10px 13px;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.25;
  white-space: nowrap;
}
.buttons button:disabled,
.toggle:disabled {
  cursor: default;
  opacity: 0.6;
}
.buttons svg,
summary svg {
  width: 16px;
  height: 16px;
}
.secondary {
  color: var(--accent);
  background: var(--panel);
  box-shadow: inset 0 0 0 1px var(--field-line);
}
.install {
  color: var(--button-ink);
  background: var(--button);
}
.install:hover {
  background: var(--button-hover);
}
details {
  margin-top: 12px;
}
summary {
  gap: 5px;
  color: var(--accent);
  cursor: pointer;
  list-style: none;
  font-size: 13px;
  width: fit-content;
  font-weight: 600;
}
summary::-webkit-details-marker {
  display: none;
}
details[open] svg {
  transform: rotate(90deg);
}
.notes {
  max-height: 184px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  background: var(--panel);
  border-radius: 10px;
  padding: 10px 14px;
  margin-top: 8px;
}
.preference {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
  justify-content: space-between;
}
.source {
  flex-wrap: wrap;
  gap: 8px 12px;
}
.source select {
  max-width: 100%;
  min-width: 0;
  padding: 9px 12px;
  color: var(--ink);
  background: var(--panel);
  border: 1px solid var(--field-line);
  border-radius: 9px;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.source select:disabled {
  opacity: 0.6;
  cursor: default;
}
.source p {
  flex-basis: 100%;
  margin: 0;
}
.toggle {
  position: relative;
  flex: none;
  width: 40px;
  height: 24px;
  border-radius: 18px;
  background: var(--sub);
}
.toggle::after {
  content: "";
  display: block;
  position: absolute;
  top: 3px;
  left: 3px;
  width: 18px;
  height: 18px;
  background: var(--card);
  border-radius: 50%;
}
.toggle[aria-checked="true"] {
  background: var(--button);
}
.toggle[aria-checked="true"]::after {
  left: 19px;
}
@media (max-width: 540px) {
  .software,
  .software.banner {
    margin-bottom: 12px;
    padding: 14px;
  }
  .release {
    gap: 10px;
  }
  .buttons {
    margin-left: 0;
  }
  .buttons button {
    min-height: 38px;
  }
  .copy {
    flex-basis: calc(100% - 54px);
  }
}
</style>
