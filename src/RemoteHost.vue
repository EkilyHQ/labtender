<script setup lang="ts">
import { ref, defineAsyncComponent, onBeforeUnmount } from "vue";
import { Settings2, ChevronDown, Pencil } from "lucide-vue-next";
import HostPlugins from "./HostPlugins.vue";
import SoftwareUpdate from "./SoftwareUpdate.vue";

const DeviceEditor = defineAsyncComponent(() => import("./Admin.vue"));
const props = defineProps<{ node: string; name: string }>();
const emit = defineEmits<{ changed: [] }>();
const base =
  "/manage/mesh/peer/" + props.node + "/manage/host/" + props.node + "/";
type Control = {
  nodeId: string;
  name: string;
  locationName: string;
  revision: string;
  lanEnabled: boolean;
  overlayOnly: boolean;
  canOverlayOnly: boolean;
  receipt?: string;
  seconds?: number;
};
const info = ref<Control>();
const expanded = ref(false);
const busy = ref(false);
const message = ref("");
const draft = ref<Pick<Control, "name" | "locationName" | "revision">>();
let timer: number;
let disposed = false;
let active: AbortController | undefined;
onBeforeUnmount(() => {
  disposed = true;
  active?.abort();
  clearTimeout(timer);
});
async function request(path: string, data?: object) {
  const controller = (active = new AbortController());
  const timeout = window.setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch(base + path, {
      signal: controller.signal,
      cache: "no-store",
      ...(data
        ? {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-Labtender": "manage",
            },
            body: JSON.stringify(data),
          }
        : {}),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok)
      throw Error(
        response.status === 404 || response.status === 403
          ? "请核对工作室成员身份及目标主机和中转主机的版本。"
          : result.detail || "主机暂时不可用",
      );
    return result;
  } finally {
    clearTimeout(timeout);
  }
}
async function refresh(path?: string, data?: object) {
  if (busy.value || disposed) return;
  busy.value = true;
  clearTimeout(timer);
  message.value = "";
  try {
    if (path) {
      await request(path, data);
      if (path === "node") draft.value = undefined;
      emit("changed");
    }
    const next = await request("control");
    if (next.nodeId !== props.node) throw Error("主机身份已变化");
    info.value = next;
  } catch (error) {
    message.value =
      error instanceof Error && error.name === "Error"
        ? error.message
        : "暂未收到确认，请重新核对主机状态。";
    if (path === "network" || info.value?.seconds != null)
      message.value += " 未确认的网络设置将在 60 秒内自动恢复。";
    info.value = undefined;
  } finally {
    busy.value = false;
    if (!disposed && expanded.value && info.value?.seconds != null)
      timer = window.setTimeout(() => refresh(), 2000);
  }
}
function toggle() {
  expanded.value = !expanded.value;
  if (expanded.value) refresh();
  else clearTimeout(timer);
}
</script>
<template>
  <section class="remote-control">
    <button class="toggle" :aria-expanded="expanded" @click="toggle">
      <Settings2 />管理此主机<ChevronDown class="push" />
    </button>
    <div v-if="expanded" class="stack">
      <p v-if="message" role="alert">
        {{ message }} <button @click="refresh()">重新读取</button>
      </p>
      <p v-else-if="!info">正在核验主机…</p>
      <template v-if="info">
        <div v-if="!draft" class="host-row">
          <div>
            <strong>{{ info.name }}</strong>
            <p>{{ info.locationName }}</p>
          </div>
          <button
            @click="
              draft = {
                name: info.name,
                locationName: info.locationName,
                revision: info.revision,
              }
            "
          >
            <Pencil />编辑名称
          </button>
        </div>
        <form
          v-else
          @submit.prevent="refresh('node', { ...draft, nodeId: node })"
        >
          <label
            >主机名称<input required maxlength="40" v-model.trim="draft.name"
          /></label>
          <label
            >地点<input
              required
              maxlength="40"
              v-model.trim="draft.locationName"
          /></label>
          <button :disabled="busy">保存名称</button>
          <button type="button" @click="draft = undefined">取消</button>
        </form>
        <div class="devices">
          <strong>设备管理</strong
          ><DeviceEditor embedded :target="{ base, name: info.name }" />
        </div>
        <fieldset :disabled="busy">
          <legend>工作室连接</legend>
          <template v-if="info.seconds != null">
            <p role="status">{{ info.seconds }} 秒内未确认将恢复原连接</p>
            <button
              :disabled="!info.receipt"
              @click="
                refresh('network', { action: 'keep', receipt: info.receipt })
              "
            >
              保留新设置
            </button>
          </template>
          <template v-else>
            <button
              :aria-pressed="info.lanEnabled"
              :disabled="info.lanEnabled"
              @click="refresh('network', { action: 'lan', enabled: true })"
            >
              自动选择
            </button>
            <button
              :aria-pressed="info.overlayOnly"
              :disabled="!info.canOverlayOnly || info.overlayOnly"
              @click="refresh('network', { action: 'overlayOnly' })"
            >
              仅 Tailscale
            </button>
            <p>切换后请在 60 秒内确认，失联将自动恢复。</p>
          </template>
        </fieldset>
        <HostPlugins
          :target="{ base, name: info.name }"
          @changed="emit('changed')"
        />
        <SoftwareUpdate :base="base" :host="name" />
      </template>
    </div>
  </section>
</template>
<style scoped>
.remote-control {
  min-width: 0;
  padding: 0 18px;
  margin-bottom: var(--gap);
  border: 1px solid var(--line);
  border-radius: 16px;
  background: var(--card);
  box-shadow: none;
  font-size: 14px;
}
button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--accent);
  padding: 7px 12px;
  min-height: 36px;
  border-radius: 9px;
  background: var(--accent-soft);
}
button svg {
  width: 16px;
  height: 16px;
}
button.toggle {
  width: 100%;
  padding: 16px 0;
  background: none;
  font-size: 16px;
  gap: 9px;
}
.toggle svg {
  width: 19px;
  height: 19px;
}
.toggle[aria-expanded="true"] .push {
  transform: rotate(180deg);
}
.remote-control .stack {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0;
  padding: 0;
  margin: 0;
  overflow-wrap: anywhere;
}
.stack > :is(.host-row, .devices, form, fieldset, p) {
  border: 0;
  border-top: 1px solid var(--line);
  margin: 0;
  padding: 15px 0;
  min-width: 0;
}
.host-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.devices {
  display: grid;
  gap: 10px;
}
strong,
legend {
  font-weight: 600;
  font-size: 15px;
}
legend {
  float: left;
  width: 100%;
  padding: 0;
  margin-bottom: 10px;
}
legend + * {
  clear: both;
}
fieldset button + button,
form button + button {
  margin-left: 8px;
}
button[aria-pressed="true"] {
  background: var(--accent);
  color: white;
  opacity: 1;
}
p {
  font-size: 13px;
  color: var(--sub);
  margin: 6px 0 0;
  line-height: 1.55;
}
p[role="alert"] {
  color: var(--alert);
}
label {
  display: grid;
  gap: 5px;
  margin-bottom: 10px;
}
input {
  width: 100%;
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 9px;
  background: var(--card);
  color: var(--ink);
}
.stack > .extensions,
.stack > .software {
  border: 0;
  border-radius: 0;
  border-top: 1px solid var(--line);
  padding: 16px 0;
  margin: 0;
  box-shadow: none;
}
@container (max-width:480px) {
  .remote-control {
    padding: 0 12px;
  }
}
</style>
