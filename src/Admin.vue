<script setup lang="ts">
import { ref, onUnmounted, nextTick, computed, watch } from "vue";
import { dark } from "./theme";
import ThemePicker from "./ThemePicker.vue";
import {
  Plus,
  Server,
  ShieldCheck,
  Palette,
  MonitorCog,
  Bot,
  ArrowLeft,
  Layers,
  Camera,
  Trash2,
  Power,
  LoaderCircle,
  RefreshCw,
  Radio,
  Pencil,
  ChevronRight,
} from "lucide-vue-next";
import "./style.css";
import "./settings.css";
import NodePanel from "./NodePanel.vue";
import AgentSetup from "./AgentSetup.vue";
import BedSamples from "./BedSamples.vue";
import BrandEditor from "./BrandEditor.vue";
import TemplateLibrary from "./TemplateLibrary.vue";
import {
  kindIcon,
  type DeviceTemplate,
  type Protocol,
  sameIdentity,
  type TemplateRequest,
} from "./templates";
const props = defineProps<{ embedded?: boolean }>();
const dashboardName = ref("");
function updateName(name: string) {
  if (props.embedded) return;
  dashboardName.value = name;
  document.title = name + " · 设备管理";
}
const addressStates = {
  checking: "正在核验新地址上的设备身份…",
  failed: "新地址未通过验证，保留原地址，稍后重试。",
  conflict: "发现同名设备或地址冲突，请核对设备的 IP。",
  unavailable: "暂时无法发现设备，可以手动填写 IP。",
  saveError: "新地址保存失败，保留原地址，稍后重试。",
};
const addressModes = {
  auto: { icon: RefreshCw, label: "自动跟随 IP" },
  confirm: { icon: Radio, label: "换 IP 需确认" },
  manual: { icon: Pencil, label: "手动设置 IP" },
};
type Device = {
  address?: {
    mode: keyof typeof addressModes;
    previous?: string;
    suggested?: string;
    status?: keyof typeof addressStates;
  };
  id?: string;
  name: string;
  host: string;
  serial: string;
  templateId: string;
  port?: number;
  path?: string;
  enabled: boolean;
  code?: string;
  online?: boolean;
  camera?: boolean | null;
  saveBedPhotos?: boolean;
  pinned?: boolean;
  certificate_sha256?: string;
};
const templates = ref<DeviceTemplate[]>([]);
const profiles = ref<Protocol[]>([]);
const template = (key: string) => templates.value.find((t) => t.id === key);
const profile = (key: string) =>
  profiles.value.find((p) => p.id === template(key)?.definition.driver);
const blank = (templateId = templates.value[0]?.id ?? ""): Device => ({
  name: "",
  host: "",
  serial: "",
  templateId,
  port: 80,
  path: "/status",
  enabled: true,
});
const list = ref<Device[]>([]),
  form = ref<Device>(blank()),
  busy = ref(false),
  message = ref(""),
  error = ref(""),
  demo = ref(false);
const library = ref<InstanceType<typeof TemplateLibrary>>();
const tab = ref(0);
const tabs = ["设备管理", "设备模板", "节点管理", "看板外观", "智能体"];
function changeTab(index: number) {
  tab.value = index;
  document.getElementById("tab-" + index)?.focus();
}
const editing = ref(false);
const viewingSamples = ref(false);
const pending = ref("");
const firstField = ref<HTMLInputElement>();
const back = ref<HTMLButtonElement>();
const activeDevice = computed(() =>
  list.value.find((d) => d.id === form.value.id),
);
const address = computed(() =>
  activeDevice.value?.enabled ? activeDevice.value.address : undefined,
);
const selectedProfile = computed(() => profile(form.value.templateId));
const availableTemplates = computed(() => {
  const current = activeDevice.value;
  return current
    ? templates.value.filter((t) =>
        sameIdentity(t.definition, template(current.templateId)?.definition),
      )
    : templates.value;
});
const hasInput = (key: string) => selectedProfile.value?.inputs.includes(key);
function chooseTemplate(key: string) {
  const old = form.value;
  if (
    !old.id &&
    !sameIdentity(
      template(key)?.definition,
      template(old.templateId)?.definition,
    )
  ) {
    form.value = { ...blank(key), name: old.name, host: old.host };
  } else form.value.templateId = key;
}
function useTemplate(key: string) {
  if (busy.value) return;
  changeTab(0);
  if (form.value.id) openEditor();
  else {
    editing.value = true;
    nextTick(() => firstField.value?.focus());
  }
  chooseTemplate(key);
}
function openEditor(d?: Device) {
  if (busy.value) return;
  if (d?.id !== form.value.id || !d) select(d);
  editing.value = true;
  nextTick(() => {
    if (!d) firstField.value?.focus();
    else if (back.value?.offsetWidth) back.value.focus();
  });
}
function closeEditor() {
  editing.value = false;
  nextTick(() =>
    (
      document.querySelector<HTMLButtonElement>(
        ".records [aria-pressed=true]",
      ) || document.querySelector<HTMLButtonElement>(".records .add")
    )?.focus(),
  );
}
const checks = ref<Record<string, boolean | null>>({});
const labels: Record<string, string> = {
  json: "JSON 响应",
  fields: "字段匹配",
  broadcast: "状态广播",
  ipp: "IPP 状态",
  identity: "设备身份",
  mqtt: "MQTT",
  telemetry: "遥测",
  camera: "摄像头",
};
watch(
  form,
  () => {
    if (!busy.value) {
      message.value = "";
      checks.value = {};
    }
  },
  { deep: true, flush: "sync" },
);
let version = "";
let editVersion = "";
let requestId = 0;
function select(d?: Device) {
  form.value = d ? { ...d } : blank();
  message.value = error.value = "";
  checks.value = {};
}
async function load(initial = false) {
  const request = ++requestId;
  const r = await fetch("/manage/devices");
  if (!r.ok) throw Error("无法读取设备列表");
  const v = await r.json();
  if (request !== requestId || (!initial && busy.value)) return;
  if (
    !initial &&
    version &&
    version !== v.version &&
    (!editVersion || editVersion !== v.editVersion)
  ) {
    error.value = "配置已在其他窗口修改，请刷新页面";
    return;
  }
  // A background move may update this device while its other fields are being edited.
  const old = activeDevice.value;
  const next = old && v.devices.find((d: Device) => d.id === old.id);
  if (old && next && old.host !== next.host && form.value.host === old.host) {
    form.value.host = next.host;
  }
  editVersion = v.editVersion;
  profiles.value = v.profiles;
  templates.value = v.templates;
  list.value = v.devices;
  if (!form.value.id && !template(form.value.templateId)) form.value = blank();
  demo.value = v.demo;
  version = v.version;
}
const editTemplate: TemplateRequest = async (action, data) => {
  if (busy.value) throw Error("正在处理另一项操作");
  busy.value = true;
  try {
    const response = await fetch("/manage/templates/" + action, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({ ...data, version }),
    });
    const result = await response.json();
    if (!response.ok) throw Error(result.detail);
    if (action !== "preview") await load(true);
    return result;
  } finally {
    busy.value = false;
  }
};
function devicePayload() {
  const d = form.value;
  const values = Object.fromEntries(
    (selectedProfile.value?.inputs ?? []).map((k) => [k, d[k as keyof Device]]),
  );
  return {
    id: d.id,
    name: d.name,
    templateId: d.templateId,
    ...(hasInput("serial") && !demo.value
      ? { saveBedPhotos: !!d.saveBedPhotos }
      : {}),
    version,
    ...values,
  };
}
async function action(a: string) {
  if (busy.value) return;
  if (
    a === "remove" &&
    !confirm(
      "从 Labtender 移除 " +
        form.value.name +
        "？这会删除本机保存的连接配置" +
        (hasInput("serial") ? "和该设备的清床照片及标注。" : "。"),
    )
  )
    return;
  busy.value = true;
  pending.value = a;
  error.value = message.value = "";
  checks.value = {};
  try {
    const r = await fetch("/manage/" + a, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify(
        a === "test" || a === "save"
          ? devicePayload()
          : a === "confirm-address"
            ? { id: form.value.id, version, host: address.value?.suggested }
            : {
                id: form.value.id,
                version,
                ...(a === "remove" && hasInput("serial")
                  ? { eraseBedPhotos: true }
                  : {}),
              },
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
    await load(true);
    if (a !== "confirm-address")
      select(list.value.find((d) => d.id === v.id) ?? list.value[0]);
    if (a === "remove") closeEditor();
    message.value = (
      {
        remove: "已移除",
        enable: "已启用",
        disable: "已停用",
        save: "已保存",
        "confirm-address": "设备地址已更新",
      } as Record<string, string>
    )[a];
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
    pending.value = "";
  }
}
load(true)
  .then(() => {
    if (!editing.value) select(list.value[0]);
  })
  .catch(() => (error.value = "无法连接管理服务"));
const timer = setInterval(() => {
  if (!busy.value) load().catch(() => (error.value = "管理连接中断"));
}, 5000);
onUnmounted(() => clearInterval(timer));
</script>
<template>
  <div
    class="settings"
    :class="embedded ? 'inline-management' : ['shell', 'management', { dark }]"
  >
    <header v-if="!embedded" class="row">
      <Server />{{ dashboardName }} <small v-if="demo">模拟数据</small
      ><span class="push muted"><ShieldCheck /> 本机管理</span>
    </header>
    <div :class="{ content: !embedded }">
      <h1>设置</h1>
      <div
        class="tabs"
        role="tablist"
        aria-label="设置分类"
        :style="{ '--active': tab }"
        @keydown.right.prevent="changeTab((tab + 1) % tabs.length)"
        @keydown.left.prevent="changeTab((tab + tabs.length - 1) % tabs.length)"
        @keydown.home.prevent="changeTab(0)"
        @keydown.end.prevent="changeTab(tabs.length - 1)"
      >
        <button
          v-for="(title, index) in tabs"
          :key="title"
          role="tab"
          :id="'tab-' + index"
          :aria-selected="tab === index"
          :aria-controls="'panel-' + index"
          :tabindex="tab === index ? 0 : -1"
          @click="tab = index"
        >
          <component
            :is="[MonitorCog, Layers, Server, Palette, Bot][index]"
          />{{ title }}
        </button>
      </div>
      <div
        v-show="tab === 0"
        role="tabpanel"
        id="panel-0"
        aria-labelledby="tab-0"
      >
        <div class="directory" :class="{ editing }">
          <div class="records">
            <div class="row heading">
              <h2>设备列表</h2>
              <span class="count">{{ list.length }} 台</span>
              <button class="add push" :disabled="busy" @click="openEditor()">
                <Plus />添加设备
              </button>
            </div>
            <div class="choices">
              <button
                v-for="d in list"
                :key="d.id"
                class="choice"
                :aria-pressed="d.id === form.id"
                :disabled="busy"
                @click="openEditor(d)"
              >
                <component
                  class="record-symbol"
                  :is="kindIcon(profile(d.templateId)?.kind)"
                />
                <span class="identity"
                  ><b>{{ d.name }}</b
                  ><span
                    >{{
                      template(d.templateId)?.definition.name ?? "模板不可用"
                    }}
                    · {{ d.host }}</span
                  ></span
                >
                <span
                  class="connection"
                  :data-tone="
                    !d.enabled ? 'neutral' : d.online ? 'ready' : 'offline'
                  "
                  ><i />{{
                    !d.enabled
                      ? "停用"
                      : d.online
                        ? "在线"
                        : d.address?.suggested
                          ? "待确认"
                          : "离线"
                  }}</span
                >
                <ChevronRight class="arrow" />
              </button>
              <p v-if="!list.length" class="muted">
                暂无设备，点击「添加设备」开始配置。
              </p>
            </div>
          </div>
          <div class="editor">
            <button
              class="back"
              ref="back"
              @click="closeEditor"
              :disabled="busy"
            >
              <ArrowLeft />设备列表
            </button>
            <form :key="form.id || 'new'" @submit.prevent="action('save')">
              <div class="row heading">
                <h2>{{ form.id ? "编辑设备" : "添加设备" }}</h2>
                <span
                  v-if="hasInput('code') && activeDevice?.enabled"
                  class="push camera-label"
                  ><Camera />摄像头{{
                    activeDevice.camera == null
                      ? "未测试"
                      : activeDevice.camera
                        ? "可用"
                        : "不可用"
                  }}</span
                >
              </div>
              <fieldset :disabled="busy">
                <div class="fields">
                  <label
                    >设备名称<input
                      ref="firstField"
                      v-model.trim="form.name"
                      maxlength="64"
                      required
                  /></label>
                  <label
                    >设备模板<select
                      :value="form.templateId"
                      :disabled="!!form.id && availableTemplates.length < 2"
                      @change="
                        chooseTemplate(
                          ($event.target as HTMLSelectElement).value,
                        )
                      "
                      required
                    >
                      <option
                        v-for="item in availableTemplates"
                        :key="item.id"
                        :value="item.id"
                      >
                        {{ item.definition.name }}
                      </option>
                    </select></label
                  >
                  <div v-if="selectedProfile" class="wide profile-hint">
                    <span>{{ selectedProfile.protocol }}</span>
                    <button
                      type="button"
                      @click="
                        changeTab(1);
                        library?.inspect(form.templateId);
                      "
                    >
                      管理模板<ChevronRight />
                    </button>
                    <p>{{ selectedProfile.help }}</p>
                  </div>
                  <p v-else-if="profiles.length" class="wide error">
                    设备模板不可用，请检查本地模板配置。
                  </p>
                  <div class="wide connection-heading">
                    <h3>连接信息</h3>
                    <span v-if="address" class="address-mode">
                      <component :is="addressModes[address.mode].icon" />
                      {{ addressModes[address.mode].label }}
                    </span>
                  </div>
                  <div
                    v-if="
                      address?.suggested && form.host === activeDevice?.host
                    "
                    class="wide address-offer"
                    role="status"
                  >
                    <div>
                      <b>发现同名设备 · {{ address.suggested }}</b>
                      <p>请核对设备上的 IP，确认后仅更新地址。</p>
                    </div>
                    <button
                      type="button"
                      class="primary"
                      @click="action('confirm-address')"
                    >
                      <LoaderCircle
                        v-if="pending === 'confirm-address'"
                        class="spin"
                      />
                      {{
                        pending === "confirm-address" ? "正在验证" : "确认切换"
                      }}
                    </button>
                  </div>
                  <p
                    v-else-if="address?.status"
                    role="status"
                    class="wide address-note"
                    :class="{ error: address.status !== 'checking' }"
                  >
                    {{ addressStates[address.status] }}
                  </p>
                  <label
                    :class="{ wide: !hasInput('serial') && !hasInput('port') }"
                    >IP 地址<input
                      v-model.trim="form.host"
                      required
                      placeholder="192.168.1.100"
                    /><small
                      v-if="
                        address?.previous &&
                        form.host === activeDevice?.host &&
                        !address.suggested
                      "
                      class="last-address"
                      aria-hidden="true"
                      >上次地址 {{ address.previous }}</small
                    ></label
                  >
                  <template v-if="hasInput('serial')"
                    ><label
                      >序列号<input
                        v-model.trim="form.serial"
                        required
                        :disabled="!!form.id"
                    /></label>
                    <label class="wide"
                      >访问码<input
                        type="password"
                        autocomplete="new-password"
                        v-model="form.code"
                        :required="!form.id"
                        maxlength="8"
                        :placeholder="
                          form.id ? '留空保留原访问码' : '8 位访问码'
                        "
                    /></label>
                    <details class="wide">
                      <summary>
                        证书指纹{{ form.pinned ? " · 已配置" : "" }}
                      </summary>
                      <label
                        >已独立验证的 SHA-256<input
                          v-model.trim="form.certificate_sha256"
                          placeholder="可选，留空保留原设置"
                      /></label></details
                  ></template>
                  <template v-else-if="hasInput('path')">
                    <label
                      >端口<input
                        type="number"
                        v-model.number="form.port"
                        required
                        min="1"
                        max="65535"
                    /></label>
                    <label class="wide"
                      >只读路径<input
                        v-model.trim="form.path"
                        required
                        maxlength="160"
                        placeholder="/status"
                    /></label>
                    <p class="wide muted">
                      仅填写设备文档标明的只读状态接口。不支持认证信息、查询参数或重定向。
                    </p>
                  </template>
                </div>
                <div class="bed-setting" v-if="hasInput('serial') && !demo">
                  <div class="bed-row">
                    <button
                      type="button"
                      role="switch"
                      :aria-checked="!!form.saveBedPhotos"
                      aria-label="保存清床照片"
                      @click="form.saveBedPhotos = !form.saveBedPhotos"
                    >
                      <span class="toggle" aria-hidden="true"></span>
                      保存清床照片
                    </button>
                    <button
                      type="button"
                      v-if="form.id"
                      class="inspect"
                      @click="viewingSamples = true"
                    >
                      查看标注<ChevronRight />
                    </button>
                  </div>
                  <p>
                    开启后，核对打印板和手动拍照可留存照片。打印到第 3
                    层，以及完成、取消或失败后约 15 秒、3 分钟和 15
                    分钟也会自动拍照。照片仅存本机，管理员可查看和标注。关闭后保留已有照片。
                  </p>
                  <p
                    v-if="
                      !!form.saveBedPhotos !== !!activeDevice?.saveBedPhotos
                    "
                    class="pending"
                  >
                    保存配置后生效
                  </p>
                </div>
                <div
                  v-if="Object.keys(checks).length"
                  role="status"
                  class="checks"
                >
                  <span v-for="(v, k) in checks" :key="k"
                    >{{ labels[k] }}
                    <b :class="{ error: v === false }">{{
                      v == null ? "未测试" : v ? "通过" : "未通过"
                    }}</b></span
                  >
                </div>
                <div class="row actions">
                  <button
                    type="button"
                    :disabled="!selectedProfile"
                    class="test"
                    @click="action('test')"
                  >
                    <LoaderCircle
                      class="spin"
                      v-if="pending === 'test'"
                    />测试连接
                  </button>
                  <button class="primary" :disabled="!selectedProfile">
                    <LoaderCircle
                      class="spin"
                      v-if="pending === 'save'"
                    />保存配置
                  </button>
                </div>
                <div v-if="form.id" class="row bottom">
                  <button
                    type="button"
                    @click="action(form.enabled ? 'disable' : 'enable')"
                  >
                    <Power />{{ form.enabled ? "停用" : "启用" }}
                  </button>
                  <button
                    type="button"
                    class="remove push"
                    @click="action('remove')"
                  >
                    <Trash2 />移除设备
                  </button>
                </div>
              </fieldset>
            </form>
            <BedSamples
              v-if="viewingSamples && activeDevice?.id"
              :key="activeDevice.id"
              :device="activeDevice.id"
              :name="activeDevice.name"
              :can-capture="
                !!(
                  activeDevice.enabled &&
                  activeDevice.saveBedPhotos &&
                  form.saveBedPhotos
                )
              "
              @close="viewingSamples = false"
            />
          </div>
        </div>
        <p v-if="error" role="alert" class="error">{{ error }}</p>
        <p role="status" class="feedback" v-if="message">{{ message }}</p>
      </div>
      <div
        v-show="tab === 1"
        role="tabpanel"
        id="panel-1"
        aria-labelledby="tab-1"
      >
        <TemplateLibrary
          ref="library"
          :templates="templates"
          :profiles="profiles"
          :devices="list"
          :busy="busy"
          :request="editTemplate"
          @use="useTemplate"
        />
      </div>
      <div
        v-show="tab === 2"
        role="tabpanel"
        id="panel-2"
        aria-labelledby="tab-2"
      >
        <NodePanel :active="tab === 2" manage />
      </div>
      <div
        v-show="tab === 3"
        role="tabpanel"
        id="panel-3"
        aria-labelledby="tab-3"
      >
        <ThemePicker />
        <BrandEditor @name="updateName" />
      </div>
      <div
        v-show="tab === 4"
        role="tabpanel"
        id="panel-4"
        aria-labelledby="tab-4"
      >
        <AgentSetup v-if="tab === 4" :embedded="embedded" :demo="demo" />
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
  max-width: 1240px;
}
button,
.camera-label,
.connection,
.management header span {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
button {
  color: var(--accent);
  font-weight: 550;
  min-height: 36px;
}
.tabs {
  --tab-width: min(112px, calc((100% - 4 * var(--tab-gap)) / 5));
  --tab-gap: 0px;
  display: flex;
  gap: var(--tab-gap);
  border-bottom: 1px solid var(--line);
  margin: 12px 0 22px;
  position: relative;
}
.tabs button {
  width: var(--tab-width);
  justify-content: center;
  height: 46px;
  border-radius: 10px 10px 0 0;
  color: var(--sub);
}
.tabs [aria-selected="true"] {
  color: var(--accent);
  font-weight: 620;
}
.tabs::after {
  position: absolute;
  content: "";
  bottom: -1px;
  left: 0;
  width: var(--tab-width);
  height: 3px;
  background: var(--accent);
  border-radius: 4px;
  transform: translateX(calc(var(--active) * (100% + var(--tab-gap))));
}
.directory {
  display: grid;
  grid-template-columns: minmax(257px, 35%) minmax(0, 1fr);
}
.records {
  border-right: 1px solid var(--line);
  min-width: 0;
}
.heading {
  min-height: 40px;
  flex-wrap: wrap;
}
h2 {
  font-size: 17px;
  margin: 0;
}
.count {
  color: var(--sub);
  font-size: 13px;
  font-weight: 600;
}
.records .heading {
  padding: 18px 18px 14px;
}
.choices {
  padding: 0 10px 12px;
}
.choice {
  width: 100%;
  padding: 14px 12px;
  gap: 10px;
  color: var(--ink);
  border-radius: 12px;
  margin: 2px 0;
}
.choice:hover {
  background: var(--bg);
}
.choice[aria-pressed="true"] {
  background: var(--accent-soft);
}
.choice svg {
  color: var(--sub);
}
.choice[aria-pressed="true"] svg {
  color: var(--accent);
}
.identity {
  display: grid;
  min-width: 0;
  gap: 3px;
}
.identity b {
  font-size: 15px;
  overflow-wrap: anywhere;
  font-weight: 600;
}
.identity span {
  overflow-wrap: anywhere;
}
.identity span,
.connection,
.camera-label {
  font-size: 12px;
  color: var(--sub);
  font-weight: 400;
}
.connection {
  margin-left: auto;
  white-space: nowrap;
}
.editor {
  padding: 18px clamp(18px, 2.3vw, 38px) 12px;
  min-width: 0;
  container-type: inline-size;
}
fieldset {
  border: 0;
  padding: 0;
  margin: 0;
  min-width: 0;
}
.fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 17px 18px;
  margin: 18px 0 22px;
}
label,
details {
  display: block;
  font-size: 13px;
  font-weight: 500;
}
.connection-heading,
.address-offer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
}
.connection-heading {
  border-top: 1px solid var(--line);
  padding-top: 18px;
}
.connection-heading h3 {
  margin: 0;
  font-size: 15px;
  letter-spacing: 0;
}
.address-mode,
.last-address {
  display: flex;
  align-items: center;
  gap: 5px;
  color: var(--sub);
  font-size: 12px;
  font-weight: 450;
}
.address-mode svg {
  width: 14px;
  height: 14px;
}
.last-address {
  margin-top: 6px;
}
.address-offer {
  padding: 14px;
  border-radius: 12px;
  background: var(--accent-soft);
}
.address-offer b {
  font-size: 14px;
  font-weight: 600;
}
.address-offer p,
.address-note {
  font-size: 13px;
  color: var(--sub);
}
.address-offer button {
  margin-inline-start: auto;
  white-space: nowrap;
}
.wide {
  grid-column: 1/-1;
}
.profile-hint {
  background: var(--panel);
  border-radius: 12px;
  padding: 10px 14px 13px;
  display: grid;
  grid-template-columns: 1fr auto;
  align-items: center;
  gap: 4px 12px;
  color: var(--sub);
  font-size: 13px;
}
.profile-hint span {
  color: var(--ink);
  font-weight: 550;
}
.profile-hint button {
  min-height: 28px;
  gap: 2px;
}
.profile-hint svg {
  width: 15px;
}
.profile-hint p,
.fields p {
  margin: 0;
  grid-column: 1/-1;
  line-height: 1.6;
}
summary {
  cursor: pointer;
  color: var(--sub);
  padding: 4px 0;
}
details label {
  margin-top: 10px;
}
input,
select {
  display: block;
  min-width: 0;
  width: 100%;
  margin-top: 6px;
  padding: 9px 11px;
  height: 42px;
  font-size: 14px;
}
.bed-setting {
  border-top: 1px solid var(--line);
  margin-bottom: 18px;
  padding-top: 12px;
}
.bed-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
  flex-wrap: wrap;
}
.bed-row [role="switch"] {
  color: var(--ink);
  font-weight: 600;
  gap: 9px;
}
.toggle {
  display: flex;
  align-items: center;
  width: 36px;
  height: 22px;
  padding: 3px;
  border-radius: 20px;
  background: var(--sub);
}
.toggle::after {
  content: "";
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: var(--card);
}
[aria-checked="true"] .toggle {
  background: var(--button);
}
[aria-checked="true"] .toggle::after {
  transform: translateX(14px);
  background: var(--button-ink);
}
.bed-row .inspect {
  gap: 2px;
  font-size: 13px;
}
.bed-row .inspect svg {
  width: 15px;
}
.bed-setting p {
  color: var(--sub);
  font-size: 13px;
  line-height: 1.6;
  margin: 4px 0 0;
}
.bed-setting .pending {
  color: var(--accent);
}
.actions {
  justify-content: flex-end;
}
.test,
.primary {
  border-radius: var(--control-radius);
  padding: 9px 15px;
  border: 1px solid var(--field-line);
  justify-content: center;
}
.bottom {
  margin-top: 24px;
  border-top: 1px solid var(--line);
  padding-top: 10px;
  font-size: 13px;
}
.bottom svg,
.camera-label svg {
  width: 15px;
}
.remove {
  color: var(--danger);
}
.error {
  color: var(--alert);
}
.checks,
.feedback {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 16px;
  background: var(--positive-soft);
  padding: 12px;
  border-radius: 8px;
  margin-bottom: 16px;
  font-size: 13px;
  color: var(--positive);
}
.back,
.arrow {
  display: none;
}
@container (max-width:390px) {
  .fields {
    grid-template-columns: 1fr;
    gap: 12px;
  }
  input,
  select {
    font-size: 16px;
  }
}
@media (max-width: 1080px) {
  .choice {
    padding: 12px 8px;
    gap: 8px;
  }
}
@media (min-width: 560px) {
  .tabs {
    --tab-gap: 6px;
  }
}
@media (min-width: 700px) and (max-width: 740px), (min-width: 960px) {
  .tabs {
    --tab-gap: 24px;
  }
}
@media (max-width: 559px) {
  .tabs button {
    font-size: 13px;
    gap: 3px;
  }
  .tabs svg {
    display: none;
  }
}
@media (max-width: 359px) {
  .tabs button {
    font-size: 12px;
  }
}
@media (max-width: 740px) {
  .directory {
    display: block;
  }
  .records {
    border: 0;
  }
  .directory:not(.editing) .editor,
  .editing .records {
    display: none;
  }
  .back,
  .arrow {
    display: inline-flex;
  }
  .back {
    margin-bottom: 6px;
  }
  .editor {
    padding: 10px 16px;
  }
  .choice[aria-pressed="true"] {
    background: transparent;
    box-shadow: none;
  }
  .tabs {
    margin: 6px 0 14px;
  }
  .test,
  .primary {
    padding: 10px;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .tabs::after {
    transition: transform 0.24s cubic-bezier(0.2, 0.75, 0.2, 1);
  }
  .tabs button:hover {
    color: var(--accent);
    background: var(--accent-soft);
  }

  .add:hover,
  .back:hover,
  .test:hover,
  .bottom button:hover {
    background: var(--bg);
  }
  .choice {
    transition:
      background-color 0.16s,
      box-shadow 0.16s;
  }
  [role="tabpanel"],
  .editor form {
    animation: reveal-panel 0.23s ease-out;
  }
}
</style>
