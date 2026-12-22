<script setup lang="ts">
import { Checkbox } from "@/components/ui/checkbox";
import { NativeSelect } from "@/components/ui/native-select";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { computed, ref } from "vue";
import {
  Download,
  LibraryBig,
  RefreshCw,
  Send,
  X,
  Plus,
  CloudDownload,
  Network,
  Trash2,
} from "@lucide/vue";
import type {
  DeviceTemplate,
  LibraryAction,
  LibraryRequest,
  StudioSource,
  UpdateState,
} from "./templates";
const props = defineProps<{
  state: UpdateState;
  demo: boolean;
  busy: boolean;
  custom: DeviceTemplate[];
  request: LibraryRequest;
}>();
const error = ref("");
const notice = ref("");
const working = ref("");
const dialog = ref<HTMLDialogElement>();
const sharing = ref(false);
const mode = ref<"peer" | "url">("url");
const name = ref("");
const url = ref("");
const peer = ref("");
const picks = ref<string[]>([]);
const peers = computed(() => props.state.peers ?? []);
const sources = computed(() => props.state.sources ?? []);
const active = computed(() => props.busy || !!working.value);
const checking = computed(
  () => props.state.checking || working.value === "official",
);
const target = computed(() => peers.value.find((p) => p.node === peer.value));
const chosen = computed(() =>
  props.custom.filter((t) => picks.value.includes(t.id)),
);
async function change(action?: LibraryAction, message = "") {
  if (active.value) return;
  error.value = notice.value = "";
  working.value = action && "action" in action ? action.action : "official";
  try {
    await props.request(action);
    notice.value = message;
    if (action && "action" in action && action.action === "subscribe") {
      name.value = url.value = "";
    }
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    working.value = "";
  }
}
function open(share: boolean) {
  error.value = notice.value = "";
  sharing.value = share;
  peer.value = peers.value[0]?.node ?? "";
  mode.value = peer.value ? "peer" : "url";
  name.value = url.value = "";
  picks.value = props.state.published?.slice() ?? [];
  dialog.value?.showModal();
}
function subscribe() {
  const label =
    name.value ||
    (mode.value === "peer" ? target.value?.name : undefined) ||
    "";
  return change(
    {
      action: "subscribe",
      name: label,
      ...(mode.value === "peer" ? { peer: peer.value } : { url: url.value }),
    },
    "已订阅，模板已加入列表",
  );
}
function remove(item: StudioSource) {
  if (confirm("停止订阅「" + item.name + "」？已连接设备仍会保留原模板。"))
    change({ action: "remove", id: item.id }, "已取消订阅");
}
function publish() {
  const ids = chosen.value.map((t) => t.id);
  if (
    confirm(
      ids.length
        ? "向所有已配对的主机发布选中的 " +
            ids.length +
            " 份模板？对方可以保存副本。"
        : "停止发布？其他主机已保存的副本会保留。",
    )
  )
    change(
      { action: "publish", ids },
      ids.length ? "已发布所选模板" : "已停止发布",
    );
}
function download() {
  const templates = Object.fromEntries(
    chosen.value.map((t) => ["item-" + t.id.slice(7), t.definition]),
  );
  const blob = new Blob(
    [JSON.stringify({ revision: Date.now(), templates }, null, 2)],
    { type: "application/json" },
  );
  if (blob.size > 512 * 1024) {
    error.value = "模板库不能超过 512 KB，请减少选择数量";
    return;
  }
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "labtender-templates.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
function checked(time: number) {
  return new Date(time * 1000).toLocaleString("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}
</script>
<template>
  <div
    class="sync border-t border-t-border text-muted-foreground text-xs wrap-anywhere"
    role="region"
    aria-label="官方模板更新"
  >
    <div class="line">
      <strong>官方模板库</strong><span>v{{ state.revision }}</span>
      <Button
        variant="link"
        size="action"
        class="right"
        :disabled="active || checking || demo"
        @click="change()"
        type="button"
      >
        <RefreshCw :class="{ spin: checking }" />{{
          checking ? "检查中" : "检查更新"
        }}
      </Button>
    </div>
    <label class="auto"
      ><Checkbox
        :disabled="active || demo"
        :model-value="state.automatic"
        @update:model-value="change({ automatic: $event === true })"
      />每天自动更新</label
    >
    <p v-if="(error && !dialog?.open) || state.error" role="alert">
      {{ error || state.error }}
    </p>
    <p v-else-if="demo">模拟模式不联网</p>
    <p v-else-if="state.checked" role="status">
      上次检查 {{ checked(state.checked) }}
    </p>
    <p>自动更新官方库和订阅库。已添加的设备保留原模板，手动换版。</p>
    <div class="line links gap-x-4.5 gap-y-2">
      <Button
        variant="soft"
        type="button"
        :disabled="active"
        @click="open(false)"
      >
        <LibraryBig />管理订阅<span v-if="sources.length">{{
          sources.length
        }}</span>
      </Button>
      <Button
        variant="soft"
        type="button"
        :disabled="active"
        @click="open(true)"
      >
        <Send />分享模板
      </Button>
    </div>
    <p v-if="sources.some((s) => s.error)" role="alert">
      部分订阅更新失败，已保留本地模板。
    </p>
    <dialog
      ref="dialog"
      :aria-label="sharing ? '分享模板' : '管理订阅'"
      @close="error = notice = ''"
      @click.self="dialog?.close()"
    >
      <div class="body">
        <header class="line">
          <h2>{{ sharing ? "分享模板" : "管理订阅" }}</h2>
          <Button
            variant="ghost"
            size="icon"
            class="right close"
            type="button"
            aria-label="关闭"
            @click="dialog?.close()"
          >
            <X />
          </Button>
        </header>
        <template v-if="!sharing">
          <div v-for="item in sources" :key="item.id" class="source">
            <div class="line">
              <Network v-if="item.peer" /><CloudDownload v-else /><strong>{{
                item.name
              }}</strong>
              <span>{{ item.count }} 份</span>
              <Button
                variant="link"
                size="action"
                class="right"
                type="button"
                :aria-label="'更新 ' + item.name"
                :disabled="active || item.checking || demo"
                @click="change({ action: 'check', id: item.id })"
              >
                <RefreshCw :class="{ spin: item.checking }" />更新
              </Button>
              <Button
                variant="link"
                size="action"
                type="button"
                :aria-label="'取消订阅 ' + item.name"
                :disabled="active || demo"
                @click="remove(item)"
              >
                <Trash2 />
              </Button>
            </div>
            <p>
              {{ item.url || "来自已配对主机"
              }}{{ item.checked ? " · 上次检查 " + checked(item.checked) : "" }}
            </p>
            <p v-if="item.error" role="alert">{{ item.error }}</p>
          </div>
          <form @submit.prevent="subscribe">
            <h3>添加工作室模板库</h3>
            <div class="segments mb-3.5">
              <Button
                variant="segment"
                size="sm"
                class="flex-1 px-1"
                type="button"
                :aria-pressed="mode === 'peer'"
                @click="mode = 'peer'"
              >
                <Network />已配对主机
              </Button>
              <Button
                variant="segment"
                size="sm"
                class="flex-1 px-1"
                type="button"
                :aria-pressed="mode === 'url'"
                @click="mode = 'url'"
              >
                <CloudDownload />HTTPS 链接
              </Button>
            </div>
            <template v-if="mode === 'peer'">
              <label v-if="peers.length"
                >主机<NativeSelect v-model="peer" required>
                  <option v-for="p in peers" :key="p.node" :value="p.node">
                    {{ p.name }}
                  </option>
                </NativeSelect></label
              >
              <p v-else>
                暂无已连接的主机。请先在「设置 → 工作室」中点开本机完成配对。
              </p>
              <p v-if="peers.length">
                对方在「管理模板 → 分享模板」发布后即可订阅。
              </p>
            </template>
            <label v-else
              >模板库链接<Input
                v-model.trim="url"
                type="url"
                required
                maxlength="512"
                placeholder="https://example.com/templates.json"
            /></label>
            <label v-if="mode === 'url' || peers.length"
              >模板库名称<Input
                v-model.trim="name"
                :required="mode === 'url'"
                :placeholder="
                  mode === 'peer' ? target?.name : '例如 工作室设备'
                "
                maxlength="40"
            /></label>
            <p>
              只订阅可信来源。订阅会下载设备定义和发现规则，连接设备仍需单独确认。
            </p>
            <div class="line bottom mt-4.5 gap-3 justify-end">
              <Button
                class="primary"
                type="submit"
                :disabled="active || demo || (mode === 'peer' && !target)"
              >
                <Plus />{{ working === "subscribe" ? "读取中…" : "订阅" }}
              </Button>
            </div>
          </form>
        </template>
        <template v-else>
          <p>
            只分享选中的本机模板。请核对名称、型号和映射字段，设备地址和访问码不会随模板导出。
          </p>
          <div v-if="custom.length" class="picks">
            <label v-for="t in custom" :key="t.id">
              <input type="checkbox" v-model="picks" :value="t.id" />
              {{ t.definition.name
              }}<span v-if="state.published?.includes(t.id)">已发布</span>
            </label>
          </div>
          <p v-else class="source">
            暂无自建模板。可以先复制一份内置模板，再编辑保存。
          </p>
          <p>
            发布后，已配对的主机可以订阅这份副本。修改模板后需重新发布。也可以导出
            JSON，放在自己的 HTTPS 网站或 GitHub 上。
          </p>
          <div class="line bottom mt-4.5 gap-3 justify-end">
            <Button
              variant="link"
              size="action"
              type="button"
              :disabled="!chosen.length"
              @click="download"
            >
              <Download />导出模板库
            </Button>
            <Button
              type="button"
              class="primary"
              :disabled="
                active || demo || (!chosen.length && !state.published?.length)
              "
              @click="publish"
            >
              {{
                chosen.length || !state.published?.length
                  ? "发布所选模板"
                  : "停止发布"
              }}
            </Button>
          </div>
        </template>
        <p v-if="error" role="alert">{{ error }}</p>
        <p v-if="notice" class="success" role="status">{{ notice }}</p>
      </div>
    </dialog>
  </div>
</template>
<style scoped>
.sync {
  margin: 16px 8px 0;
  padding: 16px 0 0;
}
.line,
label {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
strong {
  font-size: 14px;
  color: var(--foreground);
}
.right {
  margin-inline-start: auto;
}
svg {
  width: 15px;
  height: 15px;
  flex-shrink: 0;
}
label {
  margin: 8px 0;
  color: var(--foreground);
}
input[type="checkbox"] {
  width: 15px;
  height: 15px;
  margin: 0;
  accent-color: var(--accent-foreground);
}
p {
  margin: 6px 0 0;
  line-height: 1.6;
}
[role="alert"] {
  color: var(--warning);
}
.links {
  margin-top: 7px;
}
dialog {
  padding: 0;
  border: 1px solid var(--border);
  color: var(--muted-foreground);
  background: var(--card);
  border-radius: 20px;
  width: min(490px, calc(100% - 26px));
  max-height: 88dvh;
  box-shadow: 0 20px 60px #081a4529;
  overscroll-behavior: contain;
}
dialog::backdrop {
  background: #06143266;
  backdrop-filter: blur(5px);
}
.body {
  padding: 20px 22px 22px;
}
.close {
  color: var(--muted-foreground);
  background: var(--background);
  border-radius: 50%;
  width: 32px;
}
header {
  margin-bottom: 16px;
}
h2,
h3 {
  margin: 0;
  font-weight: 650;
  color: var(--foreground);
  letter-spacing: 0;
}
h2 {
  font-size: 18px;
}
h3 {
  font-size: 15px;
  margin: 0 0 14px;
}
.source,
.picks {
  margin: 12px 0 18px;
  border-bottom: 1px solid var(--border);
  padding-bottom: 12px;
}
.source strong {
  max-width: 60%;
}
.picks label {
  min-height: 32px;
}
.picks span {
  margin-inline-start: auto;
  color: var(--success);
}
form label {
  display: grid;
  gap: 6px;
  margin: 12px 0;
  font-weight: 550;
}
input:not([type="checkbox"]),
select {
  padding: 10px 12px;
  min-width: 0;
  width: 100%;
  font-size: 14px;
  font-weight: 400;
}
.success {
  color: var(--success);
}
@media (prefers-reduced-motion: no-preference) {
  .spin {
    animation: spin 1.5s linear infinite;
  }
  @keyframes spin {
    to {
      transform: rotate(1turn);
    }
  }
}
</style>
