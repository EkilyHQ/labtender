<script setup lang="ts">
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ref, defineAsyncComponent, onBeforeUnmount } from "vue";
import { Settings2, ChevronDown, Pencil } from "@lucide/vue";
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
        : path
          ? "暂未收到确认，请重新核对主机状态。"
          : "读取主机信息失败，请检查中转连接后重新读取。";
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
  <Card
    as="section"
    size="panel"
    class="remote-control mb-gutter px-4.5 py-0 text-sm"
  >
    <button
      class="toggle flex w-full items-center gap-2 py-4 text-base font-semibold text-accent-foreground"
      :aria-expanded="expanded"
      @click="toggle"
    >
      <Settings2 />管理此主机<ChevronDown class="push" />
    </button>
    <div v-if="expanded" class="stack">
      <p v-if="message" role="alert">
        {{ message }}
        <Button variant="soft" @click="refresh()">重新读取</Button>
      </p>
      <p v-else-if="!info">正在核验主机…</p>
      <template v-if="info">
        <div
          v-if="!draft"
          class="host-row flex items-center justify-between gap-3 flex-wrap"
        >
          <div>
            <strong>{{ info.name }}</strong>
            <p>{{ info.locationName }}</p>
          </div>
          <Button
            variant="soft"
            @click="
              draft = {
                name: info.name,
                locationName: info.locationName,
                revision: info.revision,
              }
            "
          >
            <Pencil />编辑名称
          </Button>
        </div>
        <form
          v-else
          @submit.prevent="refresh('node', { ...draft, nodeId: node })"
        >
          <label
            >主机名称<Input required maxlength="40" v-model.trim="draft.name"
          /></label>
          <label
            >地点<Input
              required
              maxlength="40"
              v-model.trim="draft.locationName"
          /></label>
          <Button type="submit" :disabled="busy">保存名称</Button>
          <Button variant="secondary" type="button" @click="draft = undefined"
            >取消</Button
          >
        </form>
        <div class="devices">
          <strong>设备管理</strong
          ><DeviceEditor embedded :target="{ base, name: info.name }" />
        </div>
        <fieldset :disabled="busy">
          <legend>工作室连接</legend>
          <template v-if="info.seconds != null">
            <p role="status">{{ info.seconds }} 秒内未确认将恢复原连接</p>
            <Button
              variant="soft"
              :disabled="!info.receipt"
              @click="
                refresh('network', { action: 'keep', receipt: info.receipt })
              "
            >
              保留新设置
            </Button>
          </template>
          <template v-else>
            <div class="segments w-fit max-w-full flex-wrap">
              <Button
                variant="segment"
                size="sm"
                :aria-pressed="info.lanEnabled"
                :disabled="info.lanEnabled"
                @click="refresh('network', { action: 'lan', enabled: true })"
              >
                自动选择
              </Button>
              <Button
                variant="segment"
                size="sm"
                :aria-pressed="info.overlayOnly"
                :disabled="!info.canOverlayOnly || info.overlayOnly"
                @click="refresh('network', { action: 'overlayOnly' })"
              >
                仅 Tailscale
              </Button>
            </div>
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
  </Card>
</template>
<style scoped>
.remote-control {
  border-radius: 16px;
  box-shadow: none;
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
  border-top: 1px solid var(--border);
  margin: 0;
  padding: 15px 0;
  min-width: 0;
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
form button + button {
  margin-left: 8px;
}
p {
  font-size: 13px;
  color: var(--muted-foreground);
  margin: 6px 0 0;
  line-height: 1.55;
}
p[role="alert"] {
  color: var(--warning);
}
label {
  display: grid;
  gap: 5px;
  margin-bottom: 10px;
}
.stack > .extensions,
.stack > .software {
  border: 0;
  border-radius: 0;
  border-top: 1px solid var(--border);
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
