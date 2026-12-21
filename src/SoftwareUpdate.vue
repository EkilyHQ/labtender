<script setup lang="ts">
import { NativeSelect } from "@/components/ui/native-select";
import { Card } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { computed, onBeforeUnmount, onMounted, ref, useId } from "vue";
import {
  ArrowDownToLine,
  ChevronRight,
  RefreshCw,
  PackageCheck,
} from "@lucide/vue";

const props = defineProps<{
  summary?: boolean;
  base?: string;
  host?: string;
}>();
const labelId = useId();
const sourceId = useId();
const scopeId = useId();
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
  <Card
    as="section"
    size="panel"
    v-if="status && (!summary || status.latest)"
    class="software border border-border min-w-0 bg-card p-4 mb-4.5 text-foreground text-sm"
    :class="{ banner: summary }"
    aria-label="程序更新"
  >
    <div class="release gap-3">
      <div
        class="mark bg-accent text-accent-foreground justify-center w-9.5 h-9.5 rounded-lg"
      >
        <ArrowDownToLine v-if="status.latest" /><PackageCheck v-else />
      </div>
      <div class="copy min-w-0 wrap-anywhere">
        <strong>{{
          status.latest
            ? "Labtender v" + status.latest.version + " 可更新"
            : "程序更新"
        }}</strong>
        <p aria-live="polite">{{ detail }}</p>
      </div>
      <div v-if="status.supported" class="buttons gap-2 ml-auto flex-wrap">
        <Button
          variant="outline"
          v-if="!summary && !queued"
          class="secondary"
          :disabled="checking"
          @click="request('check')"
        >
          <RefreshCw :class="{ spin: checking }" />检查更新
        </Button>
        <Button
          variant="outline"
          v-if="queued"
          class="secondary"
          :disabled="pending || status.phase === 'switching'"
          @click="request('cancel')"
        >
          {{ status.phase === "switching" ? "切换中" : "取消更新" }}
        </Button>
        <Button
          v-else-if="status.latest"
          class="install"
          :disabled="checking || !!receipt"
          @click="request('install')"
        >
          {{ status.failed ? "重试更新" : "更新" + label }}
        </Button>
      </div>
    </div>
    <p v-if="result" role="status">
      {{ result }}
      <Button variant="link" size="inline" v-if="receipt" @click="request()"
        >重新核对</Button
      >
      <Button
        variant="link"
        size="inline"
        v-if="receipt"
        @click="
          record('');
          result = '';
        "
      >
        已人工核实
      </Button>
    </p>
    <p v-if="error || status.error" class="problem" role="status">
      {{ error || status.error }}
    </p>
    <details v-if="status.latest" :key="status.latest.version" :open="!summary">
      <summary><ChevronRight />更新内容</summary>
      <p class="notes">{{ status.latest.notes || "此版本未提供更新说明。" }}</p>
    </details>
    <div
      v-if="!summary && status.supported"
      class="preference gap-3 mt-3.5 pt-3.5 border-t border-t-border justify-between"
    >
      <div>
        <strong :id="labelId">空闲时自动更新</strong>
        <p>
          每天检查官方版本。{{
            status.auto
              ? "打印、传输和待确认任务结束后再安装。"
              : "目前只提醒，手动选择何时安装。"
          }}
        </p>
      </div>
      <Switch
        :aria-labelledby="labelId"
        :model-value="status.auto"
        :disabled="checking || status.phase === 'switching'"
        @update:model-value="request('configure')"
      />
    </div>
    <div
      v-if="!summary && status.supported && status.source"
      class="preference source gap-3 mt-3.5 pt-3.5 border-t border-t-border justify-between"
    >
      <label :for="sourceId"><strong>下载源</strong></label>
      <NativeSelect
        :id="sourceId"
        :model-value="status.source"
        @change="changeSource"
        :disabled="checking || queued"
        :aria-describedby="scopeId"
      >
        <option value="auto">自动选择</option>
        <option value="github">官方直连</option>
        <option value="ghfast">国内加速 · GH Fast</option>
        <option value="ghproxy">国内加速 · GH-Proxy</option>
      </NativeSelect>
      <p :id="scopeId">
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
  </Card>
  <p v-else-if="!summary && error" class="problem" role="status">{{ error }}</p>
</template>

<style scoped>
.software {
  border-radius: 16px;
}
.software.banner {
  border-color: color-mix(in srgb, var(--accent-foreground) 20%, var(--border));
  box-shadow: var(--elevation);
  padding: 16px 20px;
}
.release,
.buttons,
.preference,
summary,
.mark {
  display: flex;
  align-items: center;
}
.release {
  flex-wrap: wrap;
}
.mark svg {
  width: 21px;
  height: 21px;
}
.copy {
  flex: 1 1 168px;
}
strong {
  font-weight: 650;
}
p {
  color: var(--muted-foreground);
  font-size: 13px;
  margin: 4px 0 0;
  line-height: 1.55;
}
.problem {
  color: var(--warning);
  margin-top: 10px;
}
summary svg {
  width: 16px;
  height: 16px;
}
details {
  margin-top: 12px;
}
summary {
  gap: 5px;
  color: var(--accent-foreground);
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
  background: var(--muted);
  border-radius: 10px;
  padding: 10px 14px;
  margin-top: 8px;
}
.source {
  flex-wrap: wrap;
  gap: 8px 12px;
}
.source select {
  max-width: 100%;
  min-width: 0;
  padding: 9px 12px;
  color: var(--foreground);
  background: var(--muted);
  border: 1px solid var(--input);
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
