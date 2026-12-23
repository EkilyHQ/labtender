<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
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
  CodeXml,
} from "@lucide/vue";
import {
  type Definition,
  type UpdateState,
  type LibraryRequest,
  type DeviceTemplate,
  type Protocol,
  type TemplateRequest,
  type Reading,
  kindIcon,
  blankDefinition,
  compareTemplate,
} from "./templates";
import TemplateFields from "./TemplateFields.vue";
import MetricList from "./MetricList.vue";
import TemplateDiscovery from "./TemplateDiscovery.vue";
import TemplateUpdates from "./TemplateUpdates.vue";
const props = defineProps<{
  profiles: Protocol[];
  templates: DeviceTemplate[];
  devices: { templateId: string }[];
  request: TemplateRequest;
  busy: boolean;
  demo: boolean;
  updates?: UpdateState;
  updateLibrary: LibraryRequest;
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
  { label: "工作室", items: props.templates.filter((t) => t.studio) },
  {
    label: "内置模板",
    items: props.templates.filter((t) => t.builtin && !t.retired && !t.source),
  },
  ...(props.updates?.sources ?? []).map((s) => ({
    label: "订阅 · " + s.name,
    items: props.templates.filter((t) => !t.studio && !t.retired && t.source === s.name),
  })),
  {
    label: "已锁定模板",
    items: props.templates.filter((t) => t.retired && used(t.id)),
  },
]);
const used = (id: string) =>
  props.devices.filter((d) => d.templateId === id).length;
const count = computed(() => (selected.value ? used(selected.value.id) : 0));
const profileFor = (id: string) => props.profiles.find((p) => p.id === id);
const draft = ref<Definition>();
const editingId = ref<string>();
const imported = ref(false);
const shown = computed(() => draft.value ?? selected.value?.definition);
const profile = computed(() => profileFor(shown.value?.driver ?? ""));
const filePicker = ref<HTMLInputElement>();
const first = ref<InstanceType<typeof Input>>();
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
  sourceVisible.value = false;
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
const locked = computed(() => !!editingId.value && count.value > 0);
const sourceVisible = ref(false);
const examples = computed(() =>
  props.templates.filter(
    (t) =>
      t.builtin &&
      !t.retired &&
      !t.source &&
      t.definition.driver === shown.value?.driver,
  ),
);
const comparison = computed(() => {
  const s = shown.value;
  const p = profile.value;
  if (!s?.model || !p || (!draft.value && selected.value?.builtin)) return;
  const example = examples.value.find((b) => b.definition.model === s.model);
  if (!example) return;
  return {
    name: example.definition.name,
    rows: compareTemplate(s, example.definition, p),
  };
});
function applyExample(item: DeviceTemplate) {
  if (!draft.value || locked.value) return;
  const keep = draft.value.name;
  const spec = JSON.parse(JSON.stringify(item.definition)) as Definition;
  const previous = examples.value.find(
    (t) => t.definition.model === draft.value?.model,
  );
  spec.name =
    keep && (!previous || keep !== unique(previous.definition.name))
      ? keep
      : unique(spec.name);
  imported.value = false;
  draft.value = spec;
}
function begin(spec?: Definition, id?: string, fromFile = false) {
  if (draft.value && !confirm("放弃尚未保存的模板？")) return;
  clear();
  const initial =
    props.profiles.find((p) => p.kind === "generic") ?? props.profiles[0];
  const value: Definition = spec
    ? JSON.parse(JSON.stringify(spec))
    : blankDefinition(initial);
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
function switchProtocol(p: Protocol) {
  if (!draft.value || locked.value || draft.value.driver === p.id) return;
  draft.value = blankDefinition(p, draft.value.name);
  sample.value = p.kind === "generic" ? sampleText : "";
  imported.value = false;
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
    nextTick(() => directory.value?.scrollIntoView({ block: "start" }));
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
        "driver",
        "model",
        "options",
        "bindings",
        "panels",
        "category",
        "interval",
        "metrics",
        "discovery",
      ]) ||
      (definition.discovery !== undefined &&
        (!permitted(definition.discovery, [
          "method",
          "models",
          "namePrefix",
          "service",
        ]) ||
          !Object.entries(definition.discovery).every(([key, value]) =>
            key === "models"
              ? Array.isArray(value) &&
                value.every((m) => typeof m === "string")
              : typeof value === "string",
          ))) ||
      (definition.options !== undefined &&
        !permitted(
          definition.options,
          props.profiles
            .find((p) => p.id === definition.driver)
            ?.sections.flatMap((s) => s.fields.map((f) => f.key)) ?? [],
        )) ||
      (definition.bindings !== undefined &&
        !permitted(
          definition.bindings,
          props.profiles
            .find((p) => p.id === definition.driver)
            ?.bindings.map((f) => f.key) ?? [],
        )) ||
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
    <div class="layout grid">
      <div class="catalog min-w-0 px-2.5 py-4 border-r border-r-border">
        <div class="tools gap-x-3 gap-y-2 flex-wrap border-b border-b-border">
          <Button
            class="primary"
            :disabled="busy || !profiles.length"
            @click="begin()"
          >
            <Plus />新建模板
          </Button>
          <Button
            variant="link"
            size="action"
            :disabled="busy || !profiles.length"
            @click="filePicker?.click()"
          >
            <FileUp />导入模板
          </Button>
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
              class="record-symbol"
              :is="kindIcon(profileFor(item.definition.driver)?.kind)"
            />
            <span class="item-text grid whitespace-normal wrap-anywhere min-w-0"
              ><b>{{ item.definition.name }}</b
              ><span>{{ profileFor(item.definition.driver)?.name }}</span></span
            >
            <span class="usage ml-auto">{{ used(item.id) }} 台</span
            ><ChevronRight class="chevron" />
          </button>
        </template>
        <TemplateUpdates
          v-if="updates"
          :state="updates"
          :custom="custom"
          :busy="busy"
          :demo="demo"
          :request="updateLibrary"
        />
      </div>
      <div class="detail min-w-0 @container">
        <button class="back" ref="back" :disabled="busy" @click="close">
          <ArrowLeft />模板列表
        </button>
        <template v-if="shown && profile && selected">
          <template v-if="!draft">
            <div
              class="line heading min-h-10 justify-between flex-wrap gap-x-3 gap-y-1.5"
            >
              <h2>{{ shown.name }}</h2>
              <Button
                class="primary"
                :disabled="busy"
                v-if="!selected.retired"
                @click="$emit('use', selected.id)"
              >
                <Plus />用此模板添加设备
              </Button>
            </div>
            <div class="caption">
              <span>{{
                selected.retired
                  ? "已锁定 · 只读"
                  : selected.source
                    ? selected.source + " · 只读"
                    : selected.builtin
                      ? "内置 · 只读"
                      : "我的模板"
              }}</span>
              <span>{{ profile.name }}</span><span v-if="shown.model">{{
                shown.model
              }}</span
              ><span>关联 {{ count }} 台</span>
            </div>
            <div
              class="row actions flex-wrap gap-x-4 gap-y-1.5 border-b border-b-border"
            >
              <Button
                variant="link"
                size="action"
                type="button"
                :disabled="busy"
                v-if="!selected.builtin"
                @click="begin(shown, selected.id)"
              >
                <Pencil />编辑模板
              </Button>
              <Button
                variant="link"
                size="action"
                :disabled="busy"
                @click="begin(shown)"
              >
                <Copy />复制模板
              </Button>
              <Button
                variant="link"
                size="action"
                :disabled="busy"
                @click="download(selected)"
              >
                <Download />导出模板
              </Button>
              <Button
                variant="link"
                size="action"
                type="button"
                :aria-expanded="sourceVisible"
                :disabled="busy"
                @click="sourceVisible = !sourceVisible"
              >
                <CodeXml />{{ sourceVisible ? "收起 JSON" : "查看 JSON" }}
              </Button>
              <Button
                variant="destructive"
                type="button"
                :disabled="busy || !!count"
                v-if="!selected.builtin"
                class="danger"
                @click="remove"
              >
                <Trash2 />删除模板
              </Button>
            </div>

            <p v-if="selected.retired" class="small">
              已保留整份原模板。{{
                selected.replacement
                  ? "可在「设置 → 工作室」中逐台选择新版，测试连接并保存。"
                  : "原来源已移除，现有设备仍可使用。"
              }}
            </p>
            <p v-if="!selected.builtin && count" class="small">
              含停用设备。移除或改用其他模板后才能删除。
            </p>
            <div v-if="sourceVisible" class="source-code">
              <p>
                下方是完整导出内容，可在其他节点导入。单台设备的地址和凭据保存在本机。
              </p>
              <pre tabindex="0" aria-label="模板 JSON">{{
                JSON.stringify(shown, null, 2)
              }}</pre>
            </div>
          </template>
          <form @submit.prevent="save">
            <fieldset :disabled="busy">
              <template v-if="draft">
                <div
                  class="line heading min-h-10 justify-between flex-wrap gap-x-3 gap-y-1.5"
                >
                  <h2>
                    {{
                      editingId
                        ? "编辑模板"
                        : imported
                          ? "导入模板"
                          : "新建模板"
                    }}
                  </h2>
                  <Button
                    variant="link"
                    size="action"
                    type="button"
                    class="muted"
                    @click="clear"
                  >
                    取消
                  </Button>
                </div>
                <p v-if="imported" class="notice">
                  已读取模板，确认内容并保存后才会加入模板库。不会自动连接设备。
                </p>
                <div
                  role="radiogroup"
                  aria-label="连接方式"
                  :aria-disabled="locked || busy"
                  class="protocols grid grid-cols-4 gap-1 bg-background p-1 rounded-md"
                >
                  <label
                    v-for="p in profiles"
                    :key="p.id"
                    :class="{ picked: draft.driver === p.id }"
                  >
                    <input
                      type="radio"
                      name="driver"
                      :checked="draft.driver === p.id"
                      :value="p.id"
                      :disabled="locked"
                      @change="switchProtocol(p)"
                    />
                    <component :is="kindIcon(p.kind)" />{{ p.name }}
                  </label>
                </div>
                <div class="starter" v-if="examples.length && !locked">
                  <span>载入内置配置</span>
                  <button
                    v-for="t of examples"
                    type="button"
                    :key="t.id"
                    @click="applyExample(t)"
                  >
                    {{ t.definition.name }}
                  </button>
                </div>
                <div
                  class="cols id-fields grid grid-cols-2 gap-3"
                  :class="{ solo: draft.model === undefined }"
                >
                  <label
                    >模板名称<Input
                      v-model="draft.name"
                      ref="first"
                      required
                      maxlength="48"
                      placeholder="给这组配置起个名字"
                  /></label>
                  <label v-if="draft.model !== undefined"
                    >{{ draft.driver === "ipp" ? "设备型号（MDL）" : "设备型号"
                    }}<Input
                      v-model.trim="draft.model"
                      :disabled="locked"
                      required
                      maxlength="48"
                      placeholder="填写实际型号"
                  /></label>
                </div>
                <TemplateDiscovery
                  :spec="draft"
                  edit
                  @change="draft.discovery = $event"
                />
                <p v-if="draft.metrics">{{ profile.help }}</p>
                <template v-if="draft.metrics">
                  <div class="cols grid grid-cols-2 gap-3">
                    <label
                      >设备分类<Input
                        v-model="draft.category"
                        maxlength="14"
                        required
                    /></label>
                    <label
                      >读取间隔（秒）<Input
                        v-model.number="draft.interval"
                        type="number"
                        min="5"
                        max="3600"
                        required
                    /></label>
                  </div>
                  <div
                    class="line divider min-h-10 justify-between flex-wrap gap-x-3 gap-y-1.5 mt-5 border-t border-t-border"
                  >
                    <h3>显示字段</h3>
                    <Button
                      variant="link"
                      size="action"
                      type="button"
                      :disabled="draft.metrics.length >= 12"
                      @click="
                        draft.metrics.push({ label: '', path: '', unit: '' })
                      "
                    >
                      <Plus />添加字段
                    </Button>
                  </div>
                  <p>
                    总览显示前三项。嵌套字段用点分隔，例如 data.temperature 或
                    sensors.0.value。
                  </p>
                  <div class="fields">
                    <div
                      class="field-titles grid items-center gap-2 mx-0 my-2 text-muted-foreground font-normal"
                      aria-hidden="true"
                    >
                      <span>显示名称</span><span>JSON 路径</span
                      ><span>单位</span>
                    </div>
                    <div
                      class="field-row grid items-center gap-2 mx-0 my-2"
                      :data-index="index + 1"
                      v-for="(m, index) in draft.metrics"
                      :key="index"
                    >
                      <Input
                        :aria-label="'字段 ' + (index + 1) + ' 名称'"
                        v-model="m.label"
                        placeholder="名称"
                        maxlength="20"
                        required
                      />
                      <Input
                        :aria-label="'字段 ' + (index + 1) + ' 路径'"
                        v-model="m.path"
                        placeholder="JSON 路径"
                        maxlength="128"
                        required
                      />
                      <Input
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
                    <Textarea
                      v-model="sample"
                      aria-label="示例 JSON"
                      placeholder="粘贴设备返回的 JSON"
                      rows="5"
                      maxlength="32768"
                      spellcheck="false"
                    />
                    <div
                      class="line min-h-10 justify-between flex-wrap gap-x-3 gap-y-1.5"
                    >
                      <Button
                        variant="link"
                        size="action"
                        type="button"
                        @click="sample = sampleText"
                      >
                        填入示例
                      </Button>
                      <Button
                        variant="soft"
                        type="button"
                        class="outlined"
                        :disabled="!sample.trim()"
                        @click="previewFields"
                      >
                        预览字段
                      </Button>
                    </div>
                    <div v-if="preview" class="preview mt-3" role="status">
                      <MetricList :items="preview" />
                      <p v-if="!anyMatch" class="danger">
                        未匹配到有效字段，请检查示例和字段路径。
                      </p>
                    </div>
                  </details>
                </template>
              </template>
              <template v-else-if="shown.metrics">
                <div class="caption">
                  设备分类 <b>{{ shown.category }}</b> · 每
                  {{ shown.interval }} 秒读取
                </div>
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
              </template>
              <TemplateDiscovery v-if="!draft" :spec="shown" :edit="false" />
              <template v-if="comparison">
                <details v-if="comparison.rows.length" class="changes">
                  <summary>
                    与内置 {{ comparison.name }} 相比，{{
                      comparison.rows.length
                    }}
                    项不同
                  </summary>
                  <table>
                    <thead>
                      <tr>
                        <th>配置项</th>
                        <th>当前配置</th>
                        <th>内置配置</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="r in comparison.rows" :key="r.field">
                        <th scope="row">{{ r.field }}</th>
                        <td>{{ r.current }}</td>
                        <td>{{ r.expected }}</td>
                      </tr>
                    </tbody>
                  </table>
                </details>
                <p v-else class="matches">
                  <Check />除名称外，配置与内置 {{ comparison.name }} 一致
                </p>
              </template>
              <TemplateFields
                :spec="shown"
                :protocol="profile"
                :edit="!!draft"
                :locked="locked"
                :key="(draft ? 'edit' : 'view') + profile.id + selection"
              />

              <div
                v-if="draft"
                class="line bottom min-h-10 justify-between flex-wrap gap-x-3 gap-y-1.5 mt-5 border-t border-t-border"
              >
                <Button
                  variant="link"
                  size="action"
                  type="button"
                  class="muted"
                  :aria-expanded="sourceVisible"
                  @click="sourceVisible = !sourceVisible"
                >
                  <CodeXml />{{ sourceVisible ? "收起 JSON" : "查看 JSON" }}
                </Button>
                <Button class="primary" type="submit">
                  <LoaderCircle v-if="busy" class="spin" />保存模板
                </Button>
              </div>
              <pre
                v-if="draft && sourceVisible"
                tabindex="0"
                aria-label="模板 JSON"
                >{{ JSON.stringify(shown, null, 2) }}</pre>
              <p v-if="!draft" class="footer-note">
                模板只描述连接与显示规则，导出时不带设备地址、访问码或现场读数。
              </p>
            </fieldset>
          </form>
        </template>
      </div>
    </div>
    <div v-if="error" class="error" role="alert">{{ error }}</div>
    <div v-if="notice" class="notice" role="status"><Check />{{ notice }}</div>
  </div>
</template>
<style scoped>
.layout {
  grid-template-columns: minmax(240px, 30%) minmax(0, 1fr);
}
.tools,
.line,
.ordering,
.notice,
button:not([data-slot]) {
  display: flex;
  align-items: center;
  gap: 6px;
}
button:not([data-slot]) {
  min-height: 36px;
  font-weight: 550;
  color: var(--accent-foreground);
  border-radius: 8px;
  justify-content: center;
  white-space: nowrap;
}
button:not([data-slot], :disabled):hover {
  background: var(--background);
}
.tools {
  padding: 0 4px 16px;
}
.group-label {
  overflow-wrap: anywhere;
  margin: 20px 10px 6px;
  color: var(--muted-foreground);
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
  color: var(--muted-foreground);
  padding: 13px 10px;
  gap: 10px;
  border-radius: 12px;
}
.item[aria-pressed="true"],
.item[aria-pressed="true"]:hover {
  background: var(--accent);
  color: var(--accent-foreground);
}
.item-text {
  gap: 3px;
}
.item-text b {
  font-size: 15px;
  color: var(--foreground);
  font-weight: 600;
}
.item-text span,
.usage,
.muted,
p {
  color: var(--muted-foreground);
  font-size: 13px;
  font-weight: 400;
  line-height: 1.6;
}
.item-text span,
.usage {
  font-size: 12px;
}
.chevron,
.back {
  display: none;
}
.detail {
  padding: 22px clamp(18px, 2.3vw, 38px);
}
fieldset {
  min-width: 0;
  border: 0;
  margin: 0;
  padding: 0;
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

  font-size: 14px;
  height: 40px;
}
.field-row,
.field-titles {
  grid-template-columns:
    minmax(0, 1fr) minmax(0, 1.6fr) minmax(58px, 0.7fr)
    96px;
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
  color: var(--destructive);
}
.divider,
.bottom {
  padding-top: 15px;
}
.actions .danger {
  margin-left: auto;
}
.summary-list {
  margin: 16px 0;
  padding: 8px 0;
  border-block: 1px solid var(--border);
}
.summary-list > div {
  display: flex;
  gap: 10px;
  justify-content: space-between;
  padding: 11px 0;
  overflow-wrap: anywhere;
}
dt {
  color: var(--muted-foreground);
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
  color: var(--accent-foreground);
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
.error,
.notice {
  margin-top: 12px;
  font-size: 13px;
  overflow-wrap: anywhere;
}
.notice {
  color: var(--success);
  padding: 10px 12px;
  background: var(--success-soft);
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
    border-top: 1px solid var(--border);
    gap: 7px;
  }
  .field-row::before {
    content: "字段 " attr(data-index);
    grid-column: 1;
    grid-row: 1;
    color: var(--muted-foreground);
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
    color: var(--muted-foreground);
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
.caption,
.starter,
.matches {
  display: flex;
  gap: 6px 12px;
  align-items: center;
  flex-wrap: wrap;
  font-size: 13px;
  color: var(--muted-foreground);
  margin: 5px 0 9px;
  overflow-wrap: anywhere;
}
.caption span + span {
  border-left: 1px solid var(--border);
  padding-left: 12px;
}
.actions {
  padding: 4px 0 9px;
}
.actions button {
  font-size: 14px;
}
.small,
.footer-note {
  margin-bottom: 0;
}
.footer-note {
  margin-top: 24px;
}
.matches {
  margin: 16px 0 0;
  color: var(--success);
}
.matches svg {
  width: 16px;
}
.protocols {
  margin-top: 13px;
}
.protocols label {
  display: flex;
  align-items: center;
  justify-content: center;
  position: relative;
  gap: 6px;
  color: var(--muted-foreground);
  min-height: 38px;
  cursor: pointer;
  border-radius: 7px;
  font-size: 13px;
  white-space: nowrap;
}
.protocols label input {
  position: absolute;
  inset: 0;
  opacity: 0;
  width: 100%;
  height: 100%;
  cursor: pointer;
  margin: 0;
}
.protocols label svg {
  width: 16px;
  height: 16px;
}
.protocols label.picked {
  color: var(--accent-foreground);
  background: var(--card);
  box-shadow: var(--selection-shadow);
  font-weight: 600;
}
.protocols label:has(input:focus-visible) {
  outline: 2px solid var(--accent-foreground);
  outline-offset: 1px;
}
.protocols label:has(:disabled):not(.picked) {
  opacity: 0.6;
}
.starter {
  margin: 9px 0 -2px;
}
.starter button {
  font-size: 13px;
  min-height: 31px;
}
.id-fields.solo {
  grid-template-columns: minmax(0, 1fr);
}
pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  background: var(--background);
  padding: 14px;
  border-radius: 9px;
  font:
    12px/1.65 ui-monospace,
    monospace;
  overflow: auto;
  max-height: 340px;
  tab-size: 2;
}
@container (max-width:520px) {
  .protocols {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .caption span + span {
    border: 0;
    padding: 0;
  }
  .actions {
    gap: 6px 12px;
  }
  .actions button {
    font-size: 13px;
  }
  .line.heading h2 {
    flex: 1 1 auto;
  }
}
@container (max-width:275px) {
  .protocols label {
    font-size: 12px;
    gap: 4px;
  }
  .protocols label svg {
    display: none;
  }
  .starter {
    gap: 6px;
  }
  .starter span {
    width: 100%;
  }
}
.changes {
  margin: 10px 0 0;
  font-size: 13px;
}
.changes table {
  border-collapse: collapse;
  width: 100%;
  table-layout: fixed;
  text-align: left;
  line-height: 1.5;
}
.changes th,
.changes td {
  padding: 8px 6px 8px 0;
  font-weight: 400;
  overflow-wrap: anywhere;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
}
.changes th {
  color: var(--muted-foreground);
}
.changes td:nth-child(2) {
  font-weight: 550;
}
.changes tr > *:first-child {
  width: 26%;
}
</style>
