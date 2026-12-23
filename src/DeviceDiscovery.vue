<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { onMounted, onUnmounted, ref } from "vue";
import {
  Check,
  ChevronDown,
  ChevronRight,
  Radio,
  RefreshCw,
} from "@lucide/vue";
import {
  kindIcon,
  retiredDevice,
  templateLabel,
  type DeviceTemplate,
  type Discovered,
  type Protocol,
} from "./templates";

const props = defineProps<{
  templates: DeviceTemplate[];
  profiles: Protocol[];
  selected: string;
  studio?: boolean;
  busy: boolean;
}>();
const emit = defineEmits<{ choose: [Discovered, string]; count: [number]; invalidate: [] }>();
const scanning = ref(false);
const loading = ref(false);
const hints = ref<Discovered[]>([]);
const message = ref("");
const expanded = ref("");
const request = new AbortController();
let timer = 0;
const key = (row: Discovered) =>
  row.discoveryToken ?? [row.host, row.driver, row.port, row.serial].join("/");
const chosen = (row: Discovered) => props.selected === (row.discoveryToken ?? row.host);
const profile = (row: Discovered) =>
  props.profiles.find((p) => p.id === row.driver);
const candidates = (row: Discovered) =>
  props.templates.filter(
    (t) =>
      !t.retired &&
      t.definition.driver === row.driver &&
      (!row.templates.length || row.templates.includes(t.id)),
  );
function title(row: Discovered) {
  if (row.templates.length === 1 && candidates(row)[0])
    return templateLabel(candidates(row)[0]);
  return row.name || row.model || profile(row)?.name;
}
function invalidate() {
  expanded.value = "";
  hints.value = [];
  if (!request.signal.aborted) emit("invalidate");
}
function choose(row: Discovered, id?: string) {
  if (props.busy) return;
  const value =
    id ?? (row.templates.length === 1 ? row.templates[0] : undefined);
  if (value && candidates(row).some((t) => t.id === value)) {
    emit("choose", row, value);
    expanded.value = "";
  } else expanded.value = expanded.value === key(row) ? "" : key(row);
}
async function find(refresh = false) {
  if (loading.value || document.hidden || request.signal.aborted) return;
  window.clearTimeout(timer);
  loading.value = true;
  if (refresh) expanded.value = "";
  try {
    const r = await fetch("/manage/discover", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({ refresh }),
      signal: request.signal,
    });
    if ([401, 403, 409].includes(r.status)) invalidate();
    const result = await r.json();
    if (!r.ok || !Array.isArray(result.devices)) throw Error();
    if (!!result.studio !== !!props.studio ||
        (props.studio && result.devices.some((d: Discovered) => !/^[a-f0-9]{64}$/.test(d.discoveryToken ?? "")))) {
      invalidate();
      throw Error();
    }
    scanning.value = result.scanning;
    hints.value = result.devices.filter((d: Discovered) => !retiredDevice(d));
    const unavailable = result.unavailable?.filter((name: string) => name !== "UDP 广播");
    message.value = unavailable?.length && !result.studio
      ? unavailable.join("、") + "不可用，可手动添加。"
      : "";
  } catch {
    if (!props.studio) hints.value = [];
    scanning.value = false;
    message.value = "暂时无法查找，可手动添加。";
  } finally {
    loading.value = false;
    if (!request.signal.aborted) emit("count", hints.value.length);
    if (!request.signal.aborted && !document.hidden)
      timer = window.setTimeout(() => find(), scanning.value ? 1400 : 20000);
  }
}
function resume() {
  if (document.hidden) window.clearTimeout(timer);
  else find();
}
onMounted(() => {
  document.addEventListener("visibilitychange", resume);
  find();
});
onUnmounted(() => {
  document.removeEventListener("visibilitychange", resume);
  request.abort();
  window.clearTimeout(timer);
});
</script>
<template>
  <div role="region" class="nearby mx-2.5 my-0" :aria-label="studio ? '工作室发现' : '局域网发现'">
    <div class="bar text-muted-foreground text-2xs">
      <Radio aria-hidden="true" />
      <h3>{{ studio ? "工作室发现" : "局域网发现" }}</h3>
      <span v-if="hints.length">{{ hints.length }} 台</span>
      <Button
        variant="link"
        size="inline"
        type="button"
        :disabled="loading || scanning"
        @click="find(true)"
        aria-label="重新查找设备"
      >
        <RefreshCw :class="{ spin: scanning }" />{{
          scanning ? "查找中" : "重新查找"
        }}
      </Button>
    </div>
    <div role="status" v-if="message || !hints.length" class="status">
      {{
        message ||
        (scanning || loading
          ? (studio ? "正在查找整个工作室的设备…" : "正在查找同一局域网内的设备…")
          : "没有发现新设备，可手动添加。")
      }}
    </div>
    <div v-for="row in hints" :key="key(row)" class="hint">
      <button
        type="button"
        class="device-hint"
        :disabled="busy"
        :aria-pressed="chosen(row)"
        :aria-expanded="
          row.templates.length !== 1 ? expanded === key(row) : undefined
        "
        @click="choose(row)"
      >
        <component class="record-symbol" :is="kindIcon(profile(row)?.kind)" />
        <span
          class="info grid gap-1 text-start min-w-0 flex-1 wrap-anywhere font-normal text-muted-foreground"
        >
          <b>{{ title(row) }}</b>
          <span v-if="studio && row.serial">尾号 {{ row.serial.slice(-4) }}</span>
          <span v-else
            >{{ row.host }}{{ row.port ? " · " + row.port : ""
            }}{{ row.serial ? " · 尾号 " + row.serial.slice(-4) : "" }}</span
          >
          <span
            v-if="row.templates.length !== 1"
            class="match text-accent-foreground"
            >{{
              row.templates.length
                ? row.templates.length + " 个模板匹配"
                : "型号待确认"
            }}
            · 选择模板</span
          >
          <span v-else-if="row.name && row.name !== title(row) && !(studio && title(row)?.endsWith(row.name))">{{
            row.name
          }}</span>
        </span>
        <Check v-if="chosen(row)" />
        <ChevronDown v-else-if="row.templates.length !== 1" />
        <ChevronRight v-else />
      </button>
      <div v-if="expanded === key(row)" class="candidates">
        <p v-if="!row.templates.length">请先核实设备型号。{{ row.model }}</p>
        <Button
          variant="link"
          size="inline"
          v-for="t in candidates(row)"
          :key="t.id"
          type="button"
          :disabled="busy"
          @click="choose(row, t.id)"
        >
          {{ templateLabel(t) }}<ChevronRight />
        </Button>
      </div>
    </div>
  </div>
</template>
<style scoped>
.nearby {
  padding: 12px 0 16px;
  border-top: 0;
}
.bar,
.device-hint,
button {
  display: flex;
  align-items: center;
  gap: 7px;
}
.bar {
  padding: 0 8px 6px;
}
.bar > svg {
  color: var(--accent-foreground);
  width: 17px;
}
h3 {
  font-size: 14px;
  font-weight: 600;
  color: var(--foreground);
  margin: 0;
  letter-spacing: 0;
}
button {
  font-size: 13px;
  color: var(--accent-foreground);
  font-weight: 550;
  border-radius: 10px;
}
button:hover:not(:disabled) {
  background: var(--accent);
}
button svg {
  width: 15px;
  height: 15px;
  flex-shrink: 0;
}
.bar button {
  margin-inline-start: auto;
  min-height: 34px;
  gap: 5px;
}
.status,
p {
  font-size: 13px;
  line-height: 1.6;
  color: var(--muted-foreground);
  margin: 0;
  padding: 2px 10px 6px;
}
.device-hint {
  width: 100%;
  text-align: start;
  gap: 10px;
  padding: 11px 10px;
  color: var(--muted-foreground);
}
.device-hint[aria-pressed="true"] {
  background: var(--accent);
  color: var(--accent-foreground);
}
.info b {
  font-size: 14px;
  font-weight: 600;
  color: var(--foreground);
}
.candidates {
  margin: 0 8px 8px 20px;
  padding: 0 0 0 9px;
  border-left: 2px solid var(--border);
}
.candidates button {
  padding: 9px 10px;
  width: 100%;
  justify-content: space-between;
  overflow-wrap: anywhere;
  text-align: start;
}
@media (prefers-reduced-motion: no-preference) {
  .spin {
    animation: search 2s linear infinite;
  }
  @keyframes search {
    to {
      transform: rotate(1turn);
    }
  }
}
@media (max-width: 740px) {
  .nearby {
    margin: 0 9px;
  }
  .device-hint {
    padding: 11px 8px;
  }
}
</style>
