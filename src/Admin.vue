<script setup lang="ts">
import { ref, onUnmounted } from "vue";
defineProps<{ embedded?: boolean }>();
const darkMode = () => window.matchMedia("(prefers-color-scheme:dark)").matches;
import { Plus, Server, ShieldCheck } from "lucide-vue-next";
import "./style.css";
import BrandEditor from "./BrandEditor.vue";
type Device = {
  id?: string;
  name: string;
  host: string;
  serial: string;
  model: string;
  enabled: boolean;
  code?: string;
  online?: boolean;
  camera?: boolean | null;
  pinned?: boolean;
  certificate_sha256?: string;
};
const blank = (): Device => ({
  name: "",
  host: "",
  serial: "",
  model: "A1",
  enabled: true,
});
const list = ref<Device[]>([]),
  form = ref<Device>(blank()),
  busy = ref(false),
  message = ref(""),
  error = ref(""),
  demo = ref(false);
const checks = ref<Record<string, boolean | null>>({});
const labels: Record<string, string> = {
  broadcast: "状态广播",
  ipp: "IPP 状态",
  identity: "设备身份",
  mqtt: "MQTT",
  telemetry: "遥测",
  camera: "摄像头",
};
let version = "";
function select(d?: Device) {
  form.value = d ? { ...d } : blank();
  message.value = error.value = "";
  checks.value = {};
}
async function load(initial = false) {
  const r = await fetch("/manage/devices");
  if (!r.ok) throw Error("无法读取设备列表");
  const v = await r.json();
  if (!initial && version && version !== v.version) {
    error.value = "配置已在其他窗口修改，请刷新页面";
    return;
  }
  list.value = v.devices;
  demo.value = v.demo;
  version = v.version;
}
async function action(a: string) {
  if (busy.value) return;
  if (
    a === "remove" &&
    !confirm(
      "从 Labtender 移除 " + form.value.name + "？这会删除本机保存的连接配置。",
    )
  )
    return;
  busy.value = true;
  error.value = message.value = "";
  checks.value = {};
  try {
    const r = await fetch("/manage/" + a, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify(
        a === "test" || a === "save"
          ? { ...form.value, version }
          : { id: form.value.id, version },
      ),
    });
    const v = await r.json();
    if (!r.ok) {
      checks.value = v.checks || {};
      throw Error(v.detail);
    }
    if (a === "test") {
      checks.value = v;
      return;
    }
    const host = form.value.host;
    await load(true);
    select(list.value.find((d) => d.host === host));
    message.value = (
      {
        remove: "已移除",
        enable: "已启用",
        disable: "已停用",
        save: "已保存",
      } as Record<string, string>
    )[a];
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
load(true)
  .then(() => select(list.value[0]))
  .catch(() => (error.value = "无法连接管理服务"));
const timer = setInterval(() => {
  if (!busy.value) load().catch(() => (error.value = "管理连接中断"));
}, 5000);
onUnmounted(() => clearInterval(timer));
</script>
<template>
  <div
    :class="
      embedded
        ? 'inline-management'
        : ['shell', 'management', { dark: darkMode() }]
    "
  >
    <header v-if="!embedded" class="row">
      <Server />Labtender <small v-if="demo">模拟数据</small
      ><span class="push muted"><ShieldCheck /> 本机管理</span>
    </header>
    <div :class="{ content: !embedded }">
      <BrandEditor />
      <div class="row title">
        <h1>设备管理</h1>
        <button class="primary push" :disabled="busy" @click="select()">
          <Plus />添加设备
        </button>
      </div>
      <div class="workspace">
        <section class="records">
          <table>
            <thead>
              <tr>
                <th>设备</th>
                <th>局域网地址</th>
                <th>遥测</th>
                <th>摄像头</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="d in list"
                :key="d.id"
                :class="{ selected: d.id === form.id }"
                @click="!busy && select(d)"
              >
                <td>
                  <button :disabled="busy">{{ d.name }}</button>
                  <div class="muted model">
                    {{
                      ["A1", "X2D"].includes(d.model)
                        ? "3D 打印机"
                        : d.model === "Smart 2 Pro"
                          ? "照片打印机"
                          : "CNC"
                    }}
                  </div>
                </td>
                <td>{{ d.host }}</td>
                <td>{{ !d.enabled ? "停用" : d.online ? "在线" : "离线" }}</td>
                <td>
                  {{
                    !d.enabled ||
                    ["Smart 2 Pro", "Makera CNC"].includes(d.model)
                      ? "—"
                      : d.camera == null
                        ? "未测试"
                        : d.camera
                          ? "可用"
                          : "不可用"
                  }}
                </td>
              </tr>
            </tbody>
          </table>
          <p v-if="!list.length">暂无设备，请在编辑区填写连接信息。</p>
        </section>
        <section>
          <form @submit.prevent="action('save')">
            <h3>{{ form.id ? "编辑设备" : "添加设备" }}</h3>
            <fieldset :disabled="busy">
              <label
                >设备名称<input
                  v-model.trim="form.name"
                  maxlength="64"
                  required
              /></label>
              <label
                >设备类型<select v-model="form.model" :disabled="!!form.id">
                  <option>A1</option>
                  <option>X2D</option>
                  <option>Smart 2 Pro</option>
                  <option>Makera CNC</option>
                </select></label
              >
              <label
                >IP 地址<input
                  v-model.trim="form.host"
                  required
                  placeholder="192.168.1.100"
              /></label>
              <template v-if="['A1', 'X2D'].includes(form.model)"
                ><label
                  >序列号<input
                    v-model.trim="form.serial"
                    required
                    :disabled="!!form.id"
                /></label>
                <label
                  >访问码<input
                    type="password"
                    autocomplete="new-password"
                    v-model="form.code"
                    :required="!form.id"
                    maxlength="8"
                    :placeholder="form.id ? '留空保留原访问码' : '8 位访问码'"
                /></label>
                <details>
                  <summary>
                    证书指纹{{ form.pinned ? " · 已配置" : "" }}
                  </summary>
                  <label
                    >已独立验证的 SHA-256<input
                      v-model.trim="form.certificate_sha256"
                      placeholder="可选，留空保留原设置"
                  /></label></details
              ></template>
              <p v-else-if="form.model === 'Makera CNC'" class="muted">
                仅监听 UDP 状态广播，不连接控制端口。
              </p>
              <p v-else class="muted">
                通过 IPP 读取设备状态，不提交打印任务。
              </p>
              <div class="row">
                <button type="button" @click="action('test')">测试连接</button
                ><button class="primary push">保存配置</button>
              </div>
              <div v-if="form.id" class="row bottom">
                <button
                  type="button"
                  @click="action(form.enabled ? 'disable' : 'enable')"
                >
                  {{ form.enabled ? "停用" : "启用" }}</button><button
                  type="button"
                  class="remove push"
                  @click="action('remove')"
                >
                  移除设备
                </button>
              </div>
            </fieldset>
          </form>
          <p v-if="busy">正在处理，请稍候…</p>
          <p v-if="error" role="alert" class="error">{{ error }}</p>
          <p role="status">{{ message }}</p>
          <div class="row" v-for="(v, k) in checks" :key="k">
            {{ labels[k]
            }}<b class="push">{{
              v == null ? "未测试" : v ? "通过" : "未通过"
            }}</b>
          </div>
        </section>
      </div>
    </div>
  </div>
</template>
<style scoped>
.management {
  display: block;
}
.management header {
  font-size: 18px;
  font-weight: 650;
}
.content {
  max-width: 1440px;
}
.records {
  padding: 0;
  overflow: auto;
}
.workspace {
  align-items: start;
}
.records p {
  padding: 16px;
}
table {
  border-collapse: collapse;
  width: 100%;
  text-align: left;
}
th,
td {
  padding: 16px;
  border-bottom: 1px solid var(--line);
  white-space: nowrap;
}
th {
  color: var(--sub);
  font-size: 13px;
}
td:first-child {
  white-space: normal;
  overflow-wrap: anywhere;
}
tr.selected {
  background: var(--pale);
}
tbody tr {
  cursor: pointer;
}
tbody tr:hover {
  background: var(--bg);
}
button,
.muted {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
button {
  font-weight: 600;
  color: var(--green);
}
.primary {
  background: #17614f;
  color: white;
  padding: 9px 15px;
  border-radius: 7px;
}
fieldset {
  border: 0;
  padding: 0;
  margin: 0;
  min-width: 0;
}
label,
details {
  display: block;
  margin: 15px 0;
  font-size: 13px;
}
input,
select {
  display: block;
  width: 100%;
  margin-top: 6px;
  padding: 9px;
  border-radius: 6px;
  background: var(--bg);
  border: 1px solid var(--line);
  font-size: 16px;
}
input:disabled,
select:disabled {
  color: var(--sub);
}
.bottom {
  margin-top: 20px;
  border-top: 1px solid var(--line);
  padding-top: 15px;
}
.remove {
  color: var(--alert);
}
@media (max-width: 1040px) {
  th,
  td {
    padding: 10px;
    font-size: 12px;
  }
}
@media (max-width: 840px) {
  .workspace {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 470px) {
  th,
  td {
    padding: 8px 4px;
    font-size: 11px;
  }
  .records td:first-child {
    max-width: 85px;
  }
}
</style>
<style scoped>
.inline-management .workspace {
  grid-template-columns: minmax(0, 1fr) clamp(305px, 27vw, 395px);
}
.inline-management td,
.inline-management th {
  padding: 14px 10px;
}
@media (max-width: 1170px) {
  .inline-management .workspace {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 470px) {
  .inline-management td,
  .inline-management th {
    padding: 10px 4px;
  }
}
.model {
  display: block;
  margin-top: 3px;
}
</style>
