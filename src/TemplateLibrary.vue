<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import {
  ArrowLeft,
  Check,
  ChevronRight,
  Copy,
  Download,
  FileUp,
  Pencil,
  Plus,
  Trash2,
  X,
  ArrowUp,
  ArrowDown,
  LoaderCircle,
} from "lucide-vue-next";
import {
  type Definition,
  type DeviceTemplate,
  type Profile,
  type TemplateRequest,
  type Reading,
  kindIcon,
  panelLabels,
} from "./templates";
import MetricList from "./MetricList.vue";
const props = defineProps<{
  profiles: Profile[];
  templates: DeviceTemplate[];
  devices: { templateId: string }[];
  request: TemplateRequest;
  busy: boolean;
}>();
defineEmits<{ use: [id: string] }>();
const selection = ref("");
const opened = ref(false);
const selected = computed(
  () =>
    props.templates.find((t) => t.id === selection.value) ?? props.templates[0],
);
const custom = computed(() => props.templates.filter((t) => !t.builtin));
const lists = computed(() => [
  { label: "我的模板", items: custom.value },
  { label: "内置模板", items: props.templates.filter((t) => t.builtin) },
]);
const used = (id: string) =>
  props.devices.filter((d) => d.templateId === id).length;
const count = computed(() => (selected.value ? used(selected.value.id) : 0));
const profileFor = (id: string) => props.profiles.find((p) => p.id === id);
const draft = ref<Definition>();
const editingId = ref<string>();
const imported = ref(false);
const shown = computed(() => draft.value ?? selected.value?.definition);
const profile = computed(() => profileFor(shown.value?.profile ?? ""));
const filePicker = ref<HTMLInputElement>();
const first = ref<HTMLInputElement>();
const back = ref<HTMLButtonElement>();
const directory = ref<HTMLElement>();
const error = ref("");
const notice = ref("");
const sample = ref("");
const preview = ref<Reading[]>();
const anyMatch = computed(() => preview.value?.some((m) => m.value != null));
const sampleText = JSON.stringify(
  { data: { temperature: 24.6, humidity: 53 } },
  null,
  2,
);
watch(
  [draft, sample],
  () => {
    preview.value = undefined;
    error.value = "";
    notice.value = "";
  },
  { deep: true, flush: "sync" },
);
function clear() {
  draft.value = undefined;
  editingId.value = undefined;
  imported.value = false;
  sample.value = "";
  preview.value = undefined;
  error.value = notice.value = "";
}
function choose(id: string) {
  if (draft.value && !confirm("放弃尚未保存的模板？")) return;
  clear();
  selection.value = id;
  opened.value = true;
  nextTick(() => {
    if (back.value?.offsetWidth) back.value.focus();
  });
}
defineExpose({
  inspect(id: string) {
    if (!draft.value) choose(id);
    else opened.value = true;
  },
});
function close() {
  clear();
  opened.value = false;
  nextTick(() =>
    directory.value
      ?.querySelector<HTMLButtonElement>("[aria-pressed=true]")
      ?.focus(),
  );
}
function unique(base: string) {
  const exists = (name: string) =>
    props.templates.some(
      (t) => t.definition.name.toLowerCase() === name.toLowerCase(),
    );
  if (!exists(base)) return base;
  for (let i = 1; ; i++) {
    const candidate =
      Array.from(base).slice(0, 38).join("") +
      " 副本" +
      (i === 1 ? "" : " " + i);
    if (!exists(candidate)) return candidate;
  }
}
function defaults(p: Profile, name = ""): Definition {
  const base = { schemaVersion: 1 as const, profile: p.id, name };
  if (p.kind !== "generic") return { ...base, panels: [...p.panels] };
  return {
    ...base,
    category: "环境监测",
    interval: 15,
    metrics: [
      { label: "温度", path: "data.temperature", unit: "°C" },
      { label: "湿度", path: "data.humidity", unit: "%" },
    ],
  };
}
function begin(spec?: Definition, id?: string, fromFile = false) {
  if (draft.value && !confirm("放弃尚未保存的模板？")) return;
  clear();
  const initial =
    props.profiles.find((p) => p.kind === "generic") ?? props.profiles[0];
  const value: Definition = spec
    ? JSON.parse(JSON.stringify(spec))
    : defaults(initial);
  if (!id) value.name = unique(value.name);
  draft.value = value;
  editingId.value = id;
  imported.value = fromFile;
  opened.value = true;
  if (!spec) sample.value = sampleText;
  nextTick(() => {
    first.value?.focus();
    first.value?.select();
  });
}
function switchProfile(event: Event) {
  const p = profileFor((event.target as HTMLSelectElement).value);
  if (!draft.value || !p) return;
  draft.value = defaults(p, draft.value.name);
  sample.value = p.kind === "generic" ? sampleText : "";
}
function move(index: number, offset: number) {
  const fields = draft.value?.metrics;
  if (fields) fields.splice(index + offset, 0, fields.splice(index, 1)[0]);
}
async function previewFields() {
  if (!draft.value) return;
  error.value = "";
  preview.value = undefined;
  try {
    const definition = {
      ...draft.value,
      name: draft.value.name.trim() || "字段预览",
    };
    preview.value = (
      await props.request("preview", { definition, sample: sample.value })
    ).metrics;
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function save() {
  if (!draft.value) return;
  if (
    editingId.value &&
    count.value &&
    !confirm("保存后会同步更新关联的 " + count.value + " 台设备，继续吗？")
  )
    return;
  error.value = "";
  try {
    const result = await props.request("save", {
      id: editingId.value,
      definition: draft.value,
    });
    clear();
    selection.value = result.id;
    notice.value = "模板已保存";
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function remove() {
  if (
    !selected.value ||
    !confirm("删除模板「" + selected.value.definition.name + "」？")
  )
    return;
  try {
    await props.request("remove", { id: selected.value.id });
    close();
    notice.value = "模板已删除";
  } catch (e) {
    error.value = (e as Error).message;
  }
}
function download(item: DeviceTemplate) {
  const text = JSON.stringify(item.definition, null, 2) + "\n";
  const url = URL.createObjectURL(
    new Blob([text], { type: "application/json" }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download =
    "labtender-" +
    item.definition.name.replace(/[^\p{L}\p{N}_-]+/gu, "-") +
    ".json";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
async function upload() {
  const input = filePicker.value!;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  error.value = notice.value = "";
  try {
    if (file.size > 32768) throw Error("模板文件不能超过 32 KB");
    const definition = JSON.parse(await file.text());
    // Avoid transmitting an accidentally selected device config to the node.
    const permitted = (value: unknown, keys: string[]) =>
      !!value &&
      typeof value === "object" &&
      !Array.isArray(value) &&
      Object.keys(value).every((k) => keys.includes(k));
    if (
      !permitted(definition, [
        "schemaVersion",
        "name",
        "profile",
        "panels",
        "category",
        "interval",
        "metrics",
      ]) ||
      (definition.metrics !== undefined &&
        (!Array.isArray(definition.metrics) ||
          !definition.metrics.every((m: unknown) =>
            permitted(m, ["label", "path", "unit"]),
          )))
    ) {
      throw Error("模板含有不支持的字段，请选择导出的模板文件");
    }
    const result = await props.request("preview", { definition });
    begin(result.definition, undefined, true);
  } catch (e) {
    error.value =
      e instanceof SyntaxError
        ? "无法读取 JSON，请选择 Labtender 模板文件"
        : (e as Error).message;
  }
}
</script>
<template>
  <div ref="directory" class="library" :class="{ opened }">
    <div class="layout">
      <div class="catalog">
        <div class="tools">
          <button
            class="primary"
            :disabled="busy || !profiles.length"
            @click="begin()"
          >
            <Plus />新建模板
          </button>
          <button
            :disabled="busy || !profiles.length"
            @click="filePicker?.click()"
          >
            <FileUp />导入模板
          </button>
          <input
            ref="filePicker"
            type="file"
            hidden
            accept=".json,application/json"
            aria-label="选择模板文件"
            @change="upload"
          />
        </div>
        <template v-for="group in lists" :key="group.label">
          <h3 v-if="group.items.length" class="group-label">
            {{ group.label }} <span>{{ group.items.length }}</span>
          </h3>
          <button
            v-for="item in group.items"
            :key="item.id"
            class="item"
            :aria-pressed="selected?.id === item.id && !draft"
            :disabled="busy"
            @click="choose(item.id)"
          >
            <component
              :is="kindIcon(profileFor(item.definition.profile)?.kind)"
            />
            <span class="item-text"
              ><b>{{ item.definition.name }}</b
              ><span>{{
                profileFor(item.definition.profile)?.protocol
              }}</span></span
            >
            <span class="usage">{{ used(item.id) }} 台</span
            ><ChevronRight class="chevron" />
          </button>
        </template>
      </div>
      <div class="detail">
        <button class="back" ref="back" :disabled="busy" @click="close">
          <ArrowLeft />模板列表
        </button>
        <form v-if="draft" @submit.prevent="save">
          <fieldset :disabled="busy">
            <div class="line">
              <h2>
                {{
                  editingId ? "编辑模板" : imported ? "导入模板" : "新建模板"
                }}
              </h2>
              <button type="button" class="muted" @click="clear">取消</button>
            </div>
            <p v-if="imported" class="notice">
              已读取模板，确认内容并保存后才会加入模板库。不会自动连接设备。
            </p>
            <div class="cols">
              <label
                >模板名称<input
                  v-model="draft.name"
                  ref="first"
                  required
                  maxlength="48"
                  placeholder="如 工作室温湿度计"
              /></label>
              <label
                >连接方式<select
                  :value="draft.profile"
                  :disabled="!!editingId && count > 0"
                  @change="switchProfile"
                >
                  <option v-for="p in profiles" :value="p.id" :key="p.id">
                    {{ p.name }}
                  </option>
                </select></label
              >
            </div>
            <p>{{ profile?.help }}</p>
            <template v-if="draft.metrics">
              <div class="cols">
                <label
                  >设备分类<input
                    v-model="draft.category"
                    maxlength="14"
                    required
                /></label>
                <label
                  >读取间隔（秒）<input
                    v-model.number="draft.interval"
                    type="number"
                    min="5"
                    max="3600"
                    required
                /></label>
              </div>
              <div class="line divider">
                <h3>显示字段</h3>
                <button
                  type="button"
                  :disabled="draft.metrics.length >= 12"
                  @click="draft.metrics.push({ label: '', path: '', unit: '' })"
                >
                  <Plus />添加字段
                </button>
              </div>
              <p>
                总览显示前三项。嵌套字段用点分隔，例如 data.temperature 或
                sensors.0.value。
              </p>
              <div class="fields">
                <div class="field-titles" aria-hidden="true">
                  <span>显示名称</span><span>JSON 路径</span><span>单位</span>
                </div>
                <div
                  class="field-row"
                  :data-index="index + 1"
                  v-for="(m, index) in draft.metrics"
                  :key="index"
                >
                  <input
                    :aria-label="'字段 ' + (index + 1) + ' 名称'"
                    v-model="m.label"
                    placeholder="名称"
                    maxlength="20"
                    required
                  />
                  <input
                    :aria-label="'字段 ' + (index + 1) + ' 路径'"
                    v-model="m.path"
                    placeholder="JSON 路径"
                    maxlength="128"
                    required
                  />
                  <input
                    :aria-label="'字段 ' + (index + 1) + ' 单位'"
                    v-model="m.unit"
                    placeholder="单位"
                    maxlength="12"
                  />
                  <div class="ordering">
                    <button
                      type="button"
                      :aria-label="'上移字段 ' + (index + 1)"
                      :disabled="!index"
                      @click="move(index, -1)"
                    >
                      <ArrowUp />
                    </button>
                    <button
                      type="button"
                      :aria-label="'下移字段 ' + (index + 1)"
                      :disabled="index === draft.metrics.length - 1"
                      @click="move(index, 1)"
                    >
                      <ArrowDown />
                    </button>
                    <button
                      type="button"
                      class="danger"
                      :aria-label="'删除字段 ' + (index + 1)"
                      :disabled="draft.metrics.length === 1"
                      @click="draft.metrics.splice(index, 1)"
                    >
                      <X />
                    </button>
                  </div>
                </div>
              </div>
              <details>
                <summary>用示例 JSON 预览</summary>
                <p>只在本节点解析，不保存示例。请移除敏感信息。</p>
                <textarea
                  v-model="sample"
                  aria-label="示例 JSON"
                  placeholder="粘贴设备返回的 JSON"
                  rows="5"
                  maxlength="32768"
                  spellcheck="false"
                />
                <div class="line">
                  <button type="button" @click="sample = sampleText">
                    填入示例
                  </button>
                  <button
                    type="button"
                    class="outlined"
                    :disabled="!sample.trim()"
                    @click="previewFields"
                  >
                    预览字段
                  </button>
                </div>
                <div v-if="preview" class="preview" role="status">
                  <MetricList :items="preview" />
                  <p v-if="!anyMatch" class="danger">
                    未匹配到有效字段，请检查示例和字段路径。
                  </p>
                </div>
              </details>
            </template>
            <template v-else-if="draft.panels && profile?.panels.length">
              <h3 class="divider">详情页显示</h3>
              <div class="options">
                <label v-for="panel in profile.panels" :key="panel"
                  ><input
                    v-model="draft.panels"
                    type="checkbox"
                    :value="panel"
                  />{{ panelLabels[panel] }}</label
                >
              </div>
              <p>只调整详情页布局，打印任务与历史记录始终保留。</p>
            </template>
            <div class="line bottom">
              <span class="muted">{{
                editingId && count
                  ? "已关联 " + count + " 台设备"
                  : "不包含单台设备的连接信息"
              }}</span>
              <button class="primary">
                <LoaderCircle v-if="busy" class="spin" />保存模板
              </button>
            </div>
          </fieldset>
        </form>
        <template v-else-if="selected && shown && profile">
          <div class="line">
            <h2>{{ shown.name }}</h2>
            <button
              class="primary"
              :disabled="busy"
              @click="$emit('use', selected.id)"
            >
              <Plus />用此模板添加设备
            </button>
          </div>
          <p>{{ profile.help }}</p>
          <dl class="summary-list">
            <div>
              <dt>连接方式</dt>
              <dd>{{ profile.protocol }}</dd>
            </div>
            <div v-if="shown.category">
              <dt>设备分类</dt>
              <dd>{{ shown.category }}</dd>
            </div>
            <div v-if="shown.interval">
              <dt>读取间隔</dt>
              <dd>{{ shown.interval }} 秒</dd>
            </div>
            <div v-if="profile.panels.length">
              <dt>详情页</dt>
              <dd>
                {{
                  [
                    "打印任务",
                    ...(shown.panels ?? []).map((p) => panelLabels[p]),
                  ].join(" · ")
                }}
              </dd>
            </div>
            <div>
              <dt>关联设备</dt>
              <dd>{{ count }} 台</dd>
            </div>
          </dl>
          <template v-if="shown.metrics">
            <h3>显示字段</h3>
            <dl class="summary-list">
              <div v-for="m in shown.metrics" :key="m.path">
                <dt>{{ m.label }} {{ m.unit }}</dt>
                <dd>
                  <code>{{ m.path }}</code>
                </dd>
              </div>
            </dl>
          </template>
          <div class="row actions">
            <button
              :disabled="busy"
              v-if="!selected.builtin"
              @click="begin(shown, selected.id)"
            >
              <Pencil />编辑模板
            </button>
            <button :disabled="busy" @click="begin(shown)">
              <Copy />复制模板
            </button>
            <button :disabled="busy" @click="download(selected)">
              <Download />导出模板
            </button>
            <button
              :disabled="busy || !!count"
              v-if="!selected.builtin"
              class="danger"
              @click="remove"
            >
              <Trash2 />删除模板
            </button>
          </div>
          <p v-if="!selected.builtin && count">
            移除或改用其他模板后才能删除。已停用的设备仍计入关联数量。
          </p>
          <p>
            {{ selected.builtin ? "内置模板可复制后修改。" : "" }}导出的 JSON
            不含设备地址、序列号、访问码或读数。
          </p>
        </template>
      </div>
    </div>
    <div v-if="error" class="error" role="alert">{{ error }}</div>
    <div v-if="notice" class="notice" role="status"><Check />{{ notice }}</div>
  </div>
</template>
<style scoped>
.layout {
  display: grid;
  grid-template-columns: minmax(256px, 34%) minmax(0, 1fr);
  border: 1px solid var(--line);
  background: var(--card);
  border-radius: 13px;
  overflow: hidden;
}
.catalog {
  min-width: 0;
  padding: 16px 10px;
  background: color-mix(in srgb, var(--bg) 45%, var(--card));
  border-right: 1px solid var(--line);
}
.tools,
.line,
.options,
.ordering,
.notice,
button {
  display: flex;
  align-items: center;
  gap: 6px;
}
button {
  min-height: 36px;
  font-weight: 550;
  color: var(--green);
  border-radius: 8px;
  justify-content: center;
  white-space: nowrap;
}
button:not(:disabled):hover {
  background: var(--bg);
}
button:disabled {
  opacity: 0.5;
}
.tools {
  gap: 16px;
  padding: 0 4px 16px;
  border-bottom: 1px solid var(--line);
}
.primary,
.outlined {
  padding: 8px 13px;
  border: 1px solid var(--line);
}
.primary {
  background: #17614f;
  color: white;
  border-color: transparent;
}
.primary:not(:disabled):hover {
  background: #124e40;
}
.group-label {
  margin: 20px 10px 6px;
  color: var(--sub);
  font-weight: 550;
  font-size: 13px;
  letter-spacing: 0;
}
.group-label span {
  margin-left: 4px;
}
.item {
  width: 100%;
  justify-content: start;
  color: var(--sub);
  padding: 13px 10px;
  gap: 10px;
}
.item[aria-pressed="true"],
.item[aria-pressed="true"]:hover {
  background: var(--pale);
  color: var(--green);
  box-shadow: inset 3px 0 var(--green);
}
.item-text {
  display: grid;
  gap: 3px;
  white-space: normal;
  overflow-wrap: anywhere;
  min-width: 0;
}
.item-text b {
  font-size: 15px;
  color: var(--ink);
  font-weight: 600;
}
.item-text span,
.usage,
.muted,
p {
  color: var(--sub);
  font-size: 13px;
  font-weight: 400;
  line-height: 1.6;
}
.item-text span,
.usage {
  font-size: 12px;
}
.usage {
  margin-left: auto;
}
.chevron,
.back {
  display: none;
}
.detail {
  padding: 22px clamp(18px, 2.3vw, 38px);
  min-width: 0;
  container-type: inline-size;
}
fieldset {
  min-width: 0;
  border: 0;
  margin: 0;
  padding: 0;
}
.line {
  min-height: 40px;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 12px;
}
h2 {
  font-size: 18px;
  line-height: 1.35;
  margin: 0;
  overflow-wrap: anywhere;
  flex: 1 1 160px;
}
h3 {
  font-size: 15px;
}
p {
  margin: 8px 0 15px;
}
.cols {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  margin: 14px 0 8px;
}
label,
.field-titles {
  display: grid;
  gap: 6px;
  font-size: 13px;
  font-weight: 500;
  min-width: 0;
}
input:not([type="checkbox"]),
textarea,
select {
  min-width: 0;
  width: 100%;
  padding: 9px 10px;
  border-radius: 7px;
  background: var(--card);
  color: var(--ink);
  border: 1px solid var(--line);
  font-size: 14px;
  height: 40px;
}
select:disabled {
  color: var(--sub);
  background: var(--bg);
}
.options {
  gap: 16px;
  flex-wrap: wrap;
  margin: 12px 0;
}
.options label {
  display: flex;
  align-items: center;
  min-height: 36px;
  cursor: pointer;
}
input[type="checkbox"] {
  width: 16px;
  height: 16px;
  accent-color: var(--green);
  margin: 0;
}
.field-row,
.field-titles {
  display: grid;
  grid-template-columns:
    minmax(0, 1fr) minmax(0, 1.6fr) minmax(58px, 0.7fr)
    96px;
  align-items: center;
  gap: 8px;
  margin: 8px 0;
}
.field-titles {
  color: var(--sub);
  font-weight: 400;
}
.ordering {
  gap: 0;
}
.ordering button {
  width: 32px;
  min-height: 36px;
}
.ordering svg {
  width: 16px;
}
.danger {
  color: var(--alert);
}
.divider,
.bottom {
  margin-top: 20px;
  padding-top: 15px;
  border-top: 1px solid var(--line);
}
.actions {
  flex-wrap: wrap;
  gap: 6px 16px;
}
.actions .danger {
  margin-left: auto;
}
.summary-list {
  margin: 16px 0;
  padding: 8px 0;
  border-block: 1px solid var(--line);
}
.summary-list > div {
  display: flex;
  gap: 10px;
  justify-content: space-between;
  padding: 11px 0;
  overflow-wrap: anywhere;
}
dt {
  color: var(--sub);
  flex-shrink: 0;
  max-width: 42%;
}
dd {
  text-align: right;
  margin: 0;
  font-weight: 500;
}
details {
  margin: 16px 0 0;
}
summary {
  color: var(--green);
  padding: 6px 0;
  cursor: pointer;
  font-weight: 500;
}
textarea {
  display: block;
  height: auto;
  font:
    13px/1.5 ui-monospace,
    monospace;
  resize: vertical;
  margin: 10px 0;
}
.preview {
  margin-top: 12px;
}
.error,
.notice {
  margin-top: 12px;
  font-size: 13px;
  overflow-wrap: anywhere;
}
.notice {
  color: var(--green);
  padding: 10px 12px;
  background: var(--pale);
  border-radius: 8px;
}
@container (max-width:480px) {
  .cols {
    grid-template-columns: minmax(0, 1fr);
  }
  input:not([type="checkbox"]),
  select {
    font-size: 16px;
  }
  .field-row,
  .field-titles {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.45fr) minmax(
        62px,
        0.75fr
      );
    gap: 5px;
  }
  .field-row input:not([type="checkbox"]) {
    padding: 6px;
  }
  .ordering {
    grid-column: 1/-1;
    justify-content: flex-end;
  }
  .ordering button {
    width: 42px;
    min-height: 38px;
  }
  .line.bottom {
    flex-direction: column-reverse;
    align-items: stretch;
    gap: 10px;
  }
  .bottom .muted {
    text-align: center;
  }
  .actions .danger {
    margin-left: 0;
  }
  .actions {
    gap: 6px 12px;
  }
}
@container (max-width: 395px) {
  .field-titles {
    display: none;
  }
  .field-row {
    grid-template-columns: minmax(0, 1fr) 82px;
    padding-block: 6px 9px;
    border-top: 1px solid var(--line);
    gap: 7px;
  }
  .field-row::before {
    content: "字段 " attr(data-index);
    grid-column: 1;
    grid-row: 1;
    color: var(--sub);
    font-size: 13px;
  }
  .field-row input:first-child {
    grid-area: 2/1;
  }
  .field-row input:nth-child(2) {
    grid-area: 3/1/4/-1;
  }
  .field-row input:nth-child(3) {
    grid-area: 2/2;
  }
  .field-row input:nth-child(3)::placeholder {
    font-size: 13px;
  }
  .ordering {
    grid-area: 1/1/2/-1;
  }
}
@media (max-width: 740px) {
  .layout {
    display: block;
  }
  .library:not(.opened) .detail,
  .opened .catalog {
    display: none;
  }
  .catalog {
    border: 0;
  }
  .item[aria-pressed="true"] {
    background: transparent;
    box-shadow: none;
    color: var(--sub);
  }
  .back,
  .chevron {
    display: flex;
  }
  .back {
    margin-bottom: 10px;
  }
  .detail {
    padding: 12px 16px;
  }
}
@media (prefers-reduced-motion: no-preference) {
  button {
    transition: background-color 0.16s;
  }
  form,
  .preview {
    animation: reveal-panel 0.2s ease-out;
  }
}
</style>
