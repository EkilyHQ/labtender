<script setup lang="ts">
import { computed, ref } from "vue";
import {
  Activity,
  ChevronRight,
  Cpu,
  HardDrive,
  MemoryStick,
  Moon,
  Sun,
  Thermometer,
  X,
  CircleAlert,
  Box,
  Clock3,
} from "lucide-vue-next";
import PrinterArt from "./PrinterArt.vue";
import "./style.css";
type Tray = {
  label: string;
  type: string | null;
  color: string | null;
  remaining: number | null;
  active: boolean;
};
type Device = {
  id: string;
  name: string;
  state: string;
  online: boolean;
  connection: string;
  updated: number | null;
  task: string | null;
  progress: number | null;
  minutes: number | null;
  layer: number | null;
  layers: number | null;
  errors: string[];
  materials: Tray[];
  temperatures: Record<string, (number | null)[]>;
};
type Snapshot = {
  system: {
    cpu: number;
    temperature: number | null;
    ram: number;
    memoryMB: number;
    disk: number;
    diskGB: number;
    uptime: number;
  };
  devices: Device[];
  demo: boolean;
  timestamp: number;
};
const data = ref<Snapshot>();
const dark = ref(
  localStorage.theme
    ? localStorage.theme === "dark"
    : matchMedia("(prefers-color-scheme:dark)").matches,
);
function theme() {
  dark.value = !dark.value;
  localStorage.theme = dark.value ? "dark" : "light";
}
const failure = ref(false);
const dialog = ref<HTMLDialogElement>(),
  selected = ref("");
const current = computed(() =>
  data.value?.devices.find((p) => p.id === selected.value),
);
const labels: Record<string, string> = {
  IDLE: "空闲",
  RUNNING: "打印中",
  PREPARE: "准备中",
  PAUSE: "已暂停",
  FINISH: "已完成",
  FAILED: "失败",
  SLICING: "切片中",
};
const temp: Record<string, string> = {
  bed: "热床",
  nozzle: "喷嘴",
  chamber: "腔体",
};
const status = (p: Device) =>
  p.online
    ? labels[p.state] || p.state
    : p.connection === "stale"
      ? "数据过期"
      : "离线";
const active = (p: Device) =>
  ["RUNNING", "PREPARE", "PAUSE", "SLICING"].includes(p.state);
const issue = (p: Device) =>
  !p.online || p.errors.length || p.state === "FAILED";
const time = (n: number | null) =>
  n
    ? new Date(n * 1000).toLocaleTimeString("zh-CN", { hour12: false })
    : "暂无";
const duration = (m: number | null) =>
  m == null
    ? "—"
    : (m >= 60 ? Math.floor(m / 60) + " 小时 " : "") + (m % 60) + " 分钟";
const stats = computed(() => {
  const s = data.value!.system;
  return [
    [Cpu, "CPU", s.cpu + "%"],
    [Thermometer, "核心温度", (s.temperature ?? "—") + " °C"],
    [MemoryStick, "内存", s.ram + "%", s.memoryMB + " MB"],
    [HardDrive, "磁盘", s.disk + "%", s.diskGB + " GB"],
  ] as const;
});
function show(p: Device) {
  selected.value = p.id;
  dialog.value?.showModal();
}
let received = 0;
function update(v: Snapshot) {
  if (!data.value || v.timestamp >= data.value.timestamp) {
    data.value = v;
    received = Date.now();
    failure.value = false;
  }
}
fetch("/api/v1/overview")
  .then((r) => r.json())
  .then(update)
  .catch(() => {
    if (!received) failure.value = true;
  });
const stream = new EventSource("/api/v1/events");
stream.onmessage = (e) => update(JSON.parse(e.data));
stream.onerror = () => {
  if (!received) failure.value = true;
};
setInterval(() => {
  if (Date.now() - received > 12000) {
    failure.value = true;
    dialog.value?.close();
  }
}, 2000);
</script>
<template>
  <div class="shell" :class="{ dark }">
    <header>
      <nav>
        <img src="/mark.svg" width="34" alt="" />Labtender<small
          v-if="data?.demo"
          >模拟数据</small
        ><button class="icon" aria-label="切换主题" @click="theme">
          <Sun v-if="dark" /><Moon v-else />
        </button>
      </nav>
    </header>
    <main>
      <div class="heading">
        <h1>实验室总览</h1>
        <span v-if="data && !failure" class="live"
          ><i />实时更新 · {{ time(data.timestamp) }}</span
        >
      </div>
      <section v-if="failure" role="alert">连接中断，正在尝试重新连接…</section>
      <section v-else-if="!data">正在获取设备状态…</section>
      <template v-else>
        <div class="summary">
          <span
            ><b
              >{{ data.devices.filter((p) => p.online).length }} /
              {{ data.devices.length }}</b
            >
            在线</span
          ><span
            ><b>{{
              data.devices.filter((p) => p.state === "RUNNING").length
            }}</b>
            打印中</span
          ><span
            ><b>{{ data.devices.filter(issue).length }}</b> 需关注</span
          >
        </div>
        <section v-if="!data.devices.length">还没有配置打印机</section>
        <div class="grid">
          <button
            class="device"
            v-for="p in data.devices"
            :key="p.id"
            @click="show(p)"
          >
            <div class="top">
              <div>
                <span
                  class="badge"
                  :class="{ warn: issue(p), busy: active(p) && !issue(p) }"
                  ><i />{{ status(p) }}</span
                >
                <h2>{{ p.name }}</h2>
                <div class="sub">
                  {{
                    p.online
                      ? p.task && p.state !== "IDLE"
                        ? p.task
                        : active(p)
                          ? "任务名未知"
                          : p.state === "IDLE"
                            ? "暂无打印任务"
                            : "暂无任务信息"
                      : "上次更新 " + time(p.updated)
                  }}
                </div>
              </div>
              <PrinterArt
                :openFrame="p.id === 'a1' || p.name.endsWith(' A1')"
              />
            </div>
            <div v-if="p.errors.length" class="error">
              <CircleAlert />{{ p.errors[0] }}
            </div>
            <div class="progress" v-if="active(p) || p.state === 'FINISH'">
              <div>
                <b>{{ p.progress ?? "—" }}%</b
                ><span>第 {{ p.layer ?? "—" }} / {{ p.layers ?? "—" }} 层</span
                ><span
                  ><Clock3 />{{
                    p.state === "FINISH"
                      ? "已结束"
                      : "剩余 " + duration(p.minutes)
                  }}</span
                >
              </div>
              <div class="track">
                <div :style="{ width: (p.progress ?? 0) + '%' }" />
              </div>
            </div>
            <div v-else class="placeholder">
              <Box />{{
                !p.online
                  ? "等待设备重新上报"
                  : p.state === "IDLE"
                    ? "等待下一次打印"
                    : status(p)
              }}
            </div>
            <div class="temps">
              <div v-for="(pair, key) in p.temperatures" :key="key">
                {{ temp[key]
                }}<strong
                  >{{ pair[0] ?? "—" }}°<em v-if="pair[1] != null">
                    / {{ pair[1] }}°</em
                  ></strong
                >
              </div>
              <span v-if="!Object.keys(p.temperatures).length"
                >暂无温度数据</span
              >
            </div>
            <div class="foot">
              <span>耗材</span>
              <div class="swatches">
                <i
                  v-for="t in p.materials"
                  :key="t.label"
                  :class="{ used: t.active, empty: !t.color }"
                  :title="t.label + ' ' + (t.type ?? '未知')"
                  :style="{
                    backgroundColor: t.color ? '#' + t.color : undefined,
                  }"
                />
              </div>
              <ChevronRight />
            </div>
          </button>
        </div>
        <section class="pi">
          <div class="pi-title">
            <Activity />
            <h2>Raspberry Pi</h2>
            <span
              >已运行 {{ Math.floor(data.system.uptime / 86400) }} 天
              {{ Math.floor(data.system.uptime / 3600) % 24 }} 小时</span
            >
          </div>
          <div class="stats">
            <div v-for="[icon, label, value, unit] in stats" :key="label">
              <span><component :is="icon" />{{ label }}</span
              ><strong
                >{{ value }} <em>{{ unit }}</em></strong
              >
            </div>
          </div>
        </section>
        <footer>Labtender · Ekily <span>采集服务正常</span></footer>
      </template>
    </main>
    <dialog ref="dialog" @click.self="dialog?.close()">
      <article v-if="current">
        <button aria-label="关闭" class="icon" @click="dialog?.close()">
          <X />
        </button>
        <h2>{{ current.name }}</h2>
        <p>{{ status(current) }} · 上次上报 {{ time(current.updated) }}</p>
        <p v-if="current.task && current.state !== 'IDLE'">
          {{ current.task }}
        </p>
        <p class="error" v-for="e in current.errors" :key="e">{{ e }}</p>
        <h3>耗材与槽位</h3>
        <p v-if="!current.materials.length">暂无槽位信息</p>
        <div class="tray" v-for="t in current.materials" :key="t.label">
          <i
            :style="{ backgroundColor: t.color ? '#' + t.color : undefined }"
          />{{ t.label }} <b>{{ t.type ?? "未知" }}</b>
          {{ t.active ? "使用中" : ""
          }}<em>{{ t.remaining == null ? "余量未知" : t.remaining + "%" }}</em>
        </div>
        <h3>当前 / 目标温度</h3>
        <p v-if="!Object.keys(current.temperatures).length">暂无温度信息</p>
        <p v-for="(pair, key) in current.temperatures" :key="key">
          {{ temp[key] }}　{{ pair[0] ?? "—" }} / {{ pair[1] ?? "—" }} °C
        </p>
      </article>
    </dialog>
  </div>
</template>
