<script setup lang="ts">
import { ref, onUnmounted, nextTick, computed, watch } from "vue";
import { dark } from "./theme";
import ThemePicker from "./ThemePicker.vue";
import {
  Plus,
  Server,
  ShieldCheck,
  Palette,
  Network,
  Bot,
  ArrowLeft,
  ExternalLink,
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
import DeviceDiscovery from "./DeviceDiscovery.vue";
import NodePanel from "./NodePanel.vue";
import OptionSheet from "./OptionSheet.vue";
import type { MappedDevice } from "./topology";
import type { Device as LiveDevice } from "./devices";
import AgentSetup from "./AgentSetup.vue";
import BedSamples from "./BedSamples.vue";
import BrandEditor from "./BrandEditor.vue";
import TemplateLibrary from "./TemplateLibrary.vue";
import {
  type DeviceTemplate,
  type UpdateState,
  type LibraryAction,
  templateLabel,
  revisionChanges,
  type Discovered,
  type Protocol,
  sameIdentity,
  type TemplateRequest,
} from "./templates";
const props = defineProps<{
  target?: { base: string; name: string };
  embedded?: boolean;
  live?: LiveDevice[];
}>();
const api = props.target?.base ?? "/manage/";
const emit = defineEmits<{ inspect: [id: string] }>();
const network = ref<InstanceType<typeof NodePanel>>();
const catalogOpen = ref(false);
const found = ref(0);
const dashboardName = ref("");
const windows = ref(false);
function updateName(name: string) {
  if (props.embedded) return;
  dashboardName.value = name;
  document.title = name + " · 选项";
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
  legacyBedPhotos?: boolean;
  pinned?: boolean;
  certificate_sha256?: string;
};
const templates = ref<DeviceTemplate[]>([]);
const updates = ref<UpdateState>();
const discoveryVersion = ref("");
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
const tabs = ["网络拓扑", "看板外观", "智能体"];
const mapped = computed<MappedDevice[]>(() => {
  const catalog = new Map(templates.value.map((t) => [t.id, t.definition]));
  const kinds = new Map(profiles.value.map((p) => [p.id, p.kind]));
  const devices: MappedDevice[] = list.value.map((d) => {
    const spec = catalog.get(d.templateId);
    return {
      id: d.id!,
      name: d.name,
      host: d.host,
      online: !!d.online && d.enabled,
      enabled: d.enabled,
      confirmAddress: !!d.address?.suggested,
      kind: spec && kinds.get(spec.driver),
      openFrame: spec?.options?.frame === "open",
    };
  });
  // Demo dashboards may include simulated machines with no admin record.
  if (demo.value && !devices.length) {
    return (props.live ?? [])
      .filter((d) => !d.id.startsWith("@"))
      .map((d) => ({ ...d, displayOnly: true }));
  }
  return devices;
});
const viewable = computed(() =>
  props.live?.some((d) => d.id === form.value.id),
);
watch(discoveryVersion, () => {
  found.value = 0;
});
function changeTab(index: number) {
  tab.value = index;
  document.getElementById("tab-" + index)?.focus();
}
const editing = ref(false);
const viewingSamples = ref(false);
const pending = ref("");
const firstField = ref<HTMLInputElement>();
function manageTemplates() {
  catalogOpen.value = true;
  if (
    form.value.id ||
    form.value.name ||
    form.value.host ||
    form.value.templateId !== templates.value[0]?.id
  )
    library.value?.inspect(form.value.templateId);
}
const activeDevice = computed(() =>
  list.value.find((d) => d.id === form.value.id),
);
const address = computed(() =>
  activeDevice.value?.enabled ? activeDevice.value.address : undefined,
);
const selectedProfile = computed(() => profile(form.value.templateId));
const pinned = computed(() => {
  const t = activeDevice.value && template(activeDevice.value.templateId);
  return t?.retired ? t : undefined;
});
const replacement = computed(() =>
  pinned.value?.replacement ? template(pinned.value.replacement) : undefined,
);
const differences = computed(() =>
  pinned.value && replacement.value && selectedProfile.value
    ? revisionChanges(
        pinned.value.definition,
        replacement.value.definition,
        selectedProfile.value,
      )
    : [],
);
const availableTemplates = computed(() => {
  const current = activeDevice.value;
  return current
    ? templates.value.filter(
        (t) =>
          (!t.retired || t.id === current.templateId) &&
          sameIdentity(t.definition, template(current.templateId)?.definition),
      )
    : templates.value.filter((t) => !t.retired);
});
const hasInput = (key: string) => selectedProfile.value?.inputs.includes(key);
function fillConnection(hint: Discovered, key: string) {
  const t = template(key);
  if (busy.value || !t || t.retired || t.definition.driver !== hint.driver)
    return;
  // A new hint can never reuse an access code, fingerprint or opt-in.
  openEditor();
  form.value = {
    ...blank(key),
    host: hint.host,
    name: hint.name || t.definition.name,
    serial: hint.serial || "",
    port: hint.port ?? 80,
  };
}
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
  catalogOpen.value = false;
  if (form.value.id) select();
  chooseTemplate(key);
  nextTick(() => firstField.value?.focus());
}
function openEditor(d?: Device) {
  if (busy.value) return;
  if (d?.id !== form.value.id || d) select(d);
  else message.value = "";
  catalogOpen.value = false;
  editing.value = true;
}
function editDevice(id: string) {
  const item = list.value.find((d) => d.id === id);
  if (item) openEditor(item);
}
function closeEditor() {
  editing.value = false;
  catalogOpen.value = false;
  viewingSamples.value = false;
  // Do not keep a typed access code while the panel is closed.
  if (form.value.id) select();
  else form.value.code = undefined;
}
const certificateReview = ref<HTMLElement>();
const candidatePin = ref("");
const acceptedPin = ref("");
function confirmCertificate() {
  if (!candidatePin.value || busy.value) return;
  acceptedPin.value = candidatePin.value;
  candidatePin.value = "";
  action("test");
}
watch(
  () => [
    form.value.id,
    form.value.host,
    form.value.serial,
    form.value.templateId,
    form.value.certificate_sha256,
    editing.value,
  ],
  () => {
    candidatePin.value = acceptedPin.value = "";
  },
  { flush: "sync" },
);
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
  const r = await fetch(api + "devices");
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
  updates.value = v.templateUpdates;
  discoveryVersion.value = v.version;
  templates.value = v.templates;
  list.value = v.devices;
  const currentTemplate = template(form.value.templateId);
  if (!form.value.id && (!currentTemplate || currentTemplate.retired)) {
    if (form.value.templateId && (form.value.host || form.value.name)) {
      error.value = "设备模板已更新，请重新选择模板";
      form.value = {
        ...blank(""),
        host: form.value.host,
        name: form.value.name,
      };
    } else if (!form.value.host && !form.value.name) form.value = blank();
  }
  windows.value = v.windows === true;
  demo.value = v.demo;
  version = v.version;
}
async function updateLibrary(action?: LibraryAction) {
  const response = await fetch("/manage/template-updates", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
    body: JSON.stringify({ version, ...action }),
  });
  const result = await response.json();
  if (!response.ok) throw Error(result.detail || "暂时无法更新");
  updates.value = result;
  await load();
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
      ? { saveBedPhotos: !!d.saveBedPhotos, bedPhotoPolicy: "studio-v1" }
      : {}),
    version,
    ...values,
    ...(acceptedPin.value ? { certificate_sha256: acceptedPin.value } : {}),
  };
}
async function action(a: string) {
  if (busy.value) return;
  if (
    a === "remove" &&
    !confirm(
      "从 Labtender 移除 " +
        form.value.name +
        "？这会删除该主机保存的连接配置" +
        (hasInput("serial")
          ? "，该设备的清床照片及标注会移入回收站，30 天后永久删除。"
          : "。"),
    )
  )
    return;
  busy.value = true;
  candidatePin.value = "";
  const requestedForm = form.value;
  pending.value = a;
  error.value = message.value = "";
  checks.value = {};
  try {
    const r = await fetch(api + a, {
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
      if (
        r.status === 409 &&
        !requestedForm.id &&
        editing.value &&
        requestedForm === form.value &&
        /^[a-f0-9]{64}$/.test(v.certificateCandidate ?? "")
      ) {
        candidatePin.value = v.certificateCandidate;
        await nextTick();
        certificateReview.value?.scrollIntoView({ block: "nearest" });
        return;
      }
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
load(true).catch(() => (error.value = "无法连接管理服务"));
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
      <div v-if="target" class="remote-devices">
        <button :disabled="busy || !profiles.length" @click="openEditor()">
          <Plus />添加设备到 {{ target.name }}
        </button>
        <button
          v-for="d in list"
          :key="d.id"
          :disabled="busy"
          @click="openEditor(d)"
        >
          <Pencil />{{ d.name }}
        </button>
      </div>
      <div v-if="!target" class="row options-title">
        <h1>选项</h1>
        <button
          v-if="tab === 0"
          class="primary push add"
          aria-label="添加设备"
          :disabled="busy || !profiles.length"
          @click="openEditor()"
        >
          <Plus />添加设备
          <span
            v-if="found"
            class="new-count"
            :title="'局域网发现 ' + found + ' 台新设备'"
            >{{ found }}</span
          >
        </button>
      </div>
      <div
        v-if="!target"
        class="tabs"
        role="tablist"
        aria-label="选项分类"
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
          <component :is="[Network, Palette, Bot][index]" />{{ title }}
        </button>
      </div>
      <div
        v-show="tab === 0"
        role="tabpanel"
        id="panel-0"
        aria-labelledby="tab-0"
      >
        <NodePanel
          v-if="!target"
          ref="network"
          :active="tab === 0"
          manage
          :devices="mapped"
          :readings="live"
          :windows="windows"
          :embedded="embedded"
          @edit="editDevice"
          @inspect="emit('inspect', $event)"
        />
        <div
          v-if="
            !target &&
            !mapped.length &&
            profiles.length &&
            !live?.some((d) => d.meshNode) &&
            !network?.hasSharedDevices
          "
          class="empty-hint"
        >
          <h3>{{ windows ? "连接你的设备" : "还没有添加设备" }}</h3>
          <p>
            通过「添加设备」选择局域网内的设备或手动配置。也可以点开本机，创建或加入工作室。
          </p>
          <button :disabled="!network?.localName" @click="network?.openLocal()">
            连接实验室<ChevronRight />
          </button>
        </div>
        <p v-if="error && !editing" role="alert" class="error">{{ error }}</p>
        <p v-if="message && !editing" role="status" class="feedback">
          {{ message }}
        </p>
        <OptionSheet
          :open="editing"
          :wide="catalogOpen || (!target && !form.id && !demo)"
          :busy="busy"
          :title="catalogOpen ? '设备模板' : (activeDevice?.name ?? '添加设备')"
          :back="catalogOpen ? '返回设备配置' : undefined"
          @back="catalogOpen = false"
          @close="closeEditor"
        >
          <template #actions>
            <button
              v-if="!catalogOpen && viewable && form.id"
              class="view"
              @click="emit('inspect', form.id)"
            >
              <ExternalLink />查看设备
            </button>
          </template>
          <div v-show="!catalogOpen" role="region" aria-label="设备配置">
            <div
              class="configuration"
              :class="{ split: !target && !form.id && !demo }"
            >
              <div v-show="!target && !form.id && !demo" class="nearby">
                <DeviceDiscovery
                  v-if="!target && tab === 0 && profiles.length && !demo"
                  :key="discoveryVersion"
                  :templates="templates"
                  :profiles="profiles"
                  :busy="busy"
                  :selected="form.id ? '' : form.host"
                  @choose="fillConnection"
                  @count="found = $event"
                />
              </div>
              <div class="editor">
                <form :key="form.id || 'new'" @submit.prevent="action('save')">
                  <div class="row heading">
                    <h2>{{ form.id ? "编辑设备" : "设备信息" }}</h2>
                    <span
                      v-if="!form.id"
                      class="owner push"
                      :title="network?.localName"
                      ><Server />{{
                        target ? "添加到 " + target.name : "添加到本机"
                      }}<span v-if="network?.localName">
                        · {{ network.localName }}</span
                      ></span
                    >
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
                          <option disabled v-if="!form.templateId" value="">
                            请选择模板
                          </option>
                          <option
                            v-for="item in availableTemplates"
                            :key="item.id"
                            :value="item.id"
                          >
                            {{ templateLabel(item) }}
                          </option>
                        </select></label
                      >
                      <div
                        v-if="
                          pinned &&
                          (form.templateId === pinned.id ||
                            form.templateId === replacement?.id)
                        "
                        class="wide profile-hint locked"
                      >
                        <span>{{
                          form.templateId === pinned.id
                            ? "已锁定原模板"
                            : "已选新版，待保存"
                        }}</span>
                        <button
                          v-if="replacement && form.templateId === pinned.id"
                          type="button"
                          @click="chooseTemplate(replacement.id)"
                        >
                          选用新版<ChevronRight />
                        </button>
                        <button
                          v-else-if="replacement"
                          type="button"
                          @click="chooseTemplate(pinned.id)"
                        >
                          保留原版
                        </button>
                        <p v-if="!replacement">
                          模板来源已移除，仍可使用当前配置。
                        </p>
                        <template v-else>
                          <p>保存后仅这台设备换版。</p>
                          <details>
                            <summary>
                              查看新版变化 · {{ differences.length }} 项
                            </summary>
                            <div v-for="item in differences" :key="item.field">
                              <b>{{ item.field }}</b> {{ item.current }} →
                              {{ item.expected }}
                            </div>
                          </details>
                        </template>
                      </div>
                      <div v-if="selectedProfile" class="wide profile-hint">
                        <span>{{ selectedProfile.protocol }}</span>
                        <button
                          type="button"
                          v-if="!target"
                          @click="manageTemplates"
                        >
                          管理模板<ChevronRight />
                        </button>
                        <p>{{ selectedProfile.help }}</p>
                      </div>
                      <div
                        v-else-if="profiles.length"
                        class="wide profile-hint"
                      >
                        <span>请选择设备模板</span
                        ><button
                          type="button"
                          v-if="!target"
                          @click="manageTemplates"
                        >
                          管理模板<ChevronRight />
                        </button>
                      </div>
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
                            pending === "confirm-address"
                              ? "正在验证"
                              : "确认切换"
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
                        :class="{
                          wide: !hasInput('serial') && !hasInput('port'),
                        }"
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
                            证书指纹{{
                              acceptedPin
                                ? " · 已核对，待保存"
                                : form.pinned
                                  ? " · 已配置"
                                  : ""
                            }}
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
                          v-if="form.id && !target"
                          class="inspect"
                          @click="viewingSamples = true"
                        >
                          查看标注<ChevronRight />
                        </button>
                      </div>
                      <p>
                        开启后，核对打印板和手动拍照可留存照片。打印到第 3
                        层，以及完成、取消或失败后约 15 秒、3 分钟和 15
                        分钟也会自动拍照。新照片将加入工作室数据集，成员可查看和标注，并自动备份到已配对的兼容主机。关闭后停止采集，已有照片和副本保留。
                      </p>
                      <p v-if="activeDevice?.legacyBedPhotos" class="pending">
                        旧版只在本机留存。升级后已暂停采集，重新开启仅共享之后的新照片，旧照片仍留在本机。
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
                    <div
                      v-if="candidatePin"
                      ref="certificateReview"
                      class="cert-review"
                      role="status"
                    >
                      <strong>请核对打印机序列号</strong>
                      <p>
                        这台打印机使用旧版证书。证书链已核验，尚未向打印机发送访问码。
                      </p>
                      <p>
                        打开 Bambu Handy → 设备 → 设置 → 固件版本，确认打印机 SN
                        与下方完全一致。
                      </p>
                      <code>{{ form.serial }}</code>
                      <button
                        type="button"
                        class="primary"
                        @click="confirmCertificate"
                      >
                        序列号一致，测试连接
                      </button>
                      <small
                        >核对后将使用此证书测试连接。点击「保存配置」后才会记住指纹。</small
                      >
                    </div>
                    <div v-else class="row actions">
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
            <p v-if="editing && error" role="alert" class="error">
              {{ error }}
            </p>
            <p role="status" class="feedback" v-if="editing && message">
              {{ message }}
            </p>
          </div>
          <div
            v-show="catalogOpen"
            role="region"
            aria-label="设备模板"
            class="template-page"
          >
            <TemplateLibrary
              v-if="!target"
              ref="library"
              :templates="templates"
              :profiles="profiles"
              :devices="list"
              :busy="busy"
              :request="editTemplate"
              :updates="updates"
              :update-library="updateLibrary"
              :demo="demo"
              @use="useTemplate"
            />
          </div>
        </OptionSheet>
      </div>
      <div
        v-if="!target"
        v-show="tab === 1"
        role="tabpanel"
        id="panel-1"
        aria-labelledby="tab-1"
      >
        <ThemePicker />
        <BrandEditor :embedded="embedded" @name="updateName" />
      </div>
      <div
        v-if="!target"
        v-show="tab === 2"
        role="tabpanel"
        id="panel-2"
        aria-labelledby="tab-2"
      >
        <AgentSetup v-if="tab === 2" :embedded="embedded" :demo="demo" />
      </div>
    </div>
  </div>
</template>
<style scoped>
.remote-devices {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.remote-devices button {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--accent);
  background: var(--accent-soft);
  min-height: 36px;
  font-weight: 600;
  padding: 7px 12px;
  border-radius: 9px;
  font-size: 13px;
  text-align: left;
  overflow-wrap: anywhere;
}
.remote-devices svg {
  width: 16px;
}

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
  --tab-width: min(112px, calc((100% - 2 * var(--tab-gap)) / 3));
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
.options-title {
  min-height: 40px;
}
.add svg,
.view svg {
  height: 16px;
  width: 16px;
}
.new-count {
  display: inline-block;
  border-radius: 999px;
  background: #fff3;
  font-size: 12px;
  padding: 0 6px;
}
.empty-hint {
  padding: 18px 2px;
  color: var(--sub);
  font-size: 13px;
}
.empty-hint h3 {
  color: var(--ink);
}
.empty-hint p {
  display: inline;
  margin-right: 12px;
}
.configuration.split {
  display: grid;
  grid-template-columns: minmax(278px, 32%) minmax(0, 1fr);
}
.nearby {
  min-width: 0;
  background: var(--panel);
  padding: 9px;
  border-right: 1px solid var(--line);
}
.heading {
  min-height: 34px;
  flex-wrap: wrap;
}
h2 {
  font-size: 17px;
  margin: 0;
}
.camera-label,
.view {
  font-size: 13px;
}
.owner {
  font-size: 12px;
  color: var(--sub);
  display: flex;
  align-items: center;
  min-width: 0;
  max-width: 69%;
  gap: 4px;
  white-space: nowrap;
}
.owner svg {
  width: 14px;
  height: 14px;
  flex-shrink: 0;
}
.owner span {
  overflow: hidden;
  text-overflow: ellipsis;
}
.camera-label {
  color: var(--sub);
  font-weight: 400;
}
.template-page {
  padding: 18px;
}
.feedback,
.configuration ~ .error {
  margin: 12px 22px;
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
.locked details {
  grid-column: 1 / -1;
  overflow-wrap: anywhere;
  line-height: 1.6;
}
.locked details div {
  padding: 6px 0;
  border-top: 1px solid var(--line);
}
.locked details b {
  color: var(--ink);
  font-weight: 550;
  margin-right: 5px;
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
.cert-review {
  display: grid;
  gap: 8px;
  padding: 16px;
  border-radius: 12px;
  background: var(--accent-soft);
  font-size: 14px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.cert-review p {
  margin: 0;
}
.cert-review code {
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 0.06em;
}
.cert-review button {
  justify-self: start;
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
  .configuration.split {
    display: block;
  }
  .nearby {
    border-right: 0;
    border-bottom: 1px solid var(--line);
    padding: 0 4px;
  }
  .editor {
    padding: 14px 16px;
  }
  .template-page {
    padding: 10px;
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

  .test:hover,
  .bottom button:hover {
    background: var(--bg);
  }
  [role="tabpanel"],
  .editor form {
    animation: reveal-panel 0.23s ease-out;
  }
}
</style>
