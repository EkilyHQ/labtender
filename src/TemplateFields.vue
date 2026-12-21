<script setup lang="ts">
import { NativeSelect } from "@/components/ui/native-select";
import { Input } from "@/components/ui/input";
import { computed } from "vue";
import { Check, ChevronDown, Link2, TableProperties } from "@lucide/vue";
import {
  panelLabels,
  optionText,
  type Definition,
  type Protocol,
  type OptionField,
} from "./templates";
const props = defineProps<{
  spec: Definition;
  protocol: Protocol;
  edit: boolean;
  locked: boolean;
}>();
const inputs: Record<string, string> = {
  host: "IP 地址",
  serial: "序列号",
  code: "访问码",
  certificate_sha256: "证书指纹（可选）",
  path: "只读路径",
  port: "端口",
};
const requires = computed(() =>
  props.protocol.inputs.map((k) => inputs[k] ?? k).join("、"),
);
const mutable = computed(() => props.edit && !props.locked);
const available = (f: OptionField) =>
  !f.when || props.spec.options?.[f.when[0]] === f.when[1];
function sync(key: string) {
  const d = props.spec;
  if (!d.options) return;
  for (const s of props.protocol.sections)
    for (const f of s.fields) if (!available(f)) d.options[f.key] = f.default;
  if (key === "camera" && d.panels) {
    const rest = d.panels.filter((k) => k !== "camera");
    d.panels = d.options.camera === "none" ? rest : ["camera", ...rest];
  }
}
const destinations = computed(() =>
  props.protocol.panels
    .filter((k) => props.spec.panels?.includes(k))
    .map((k) => panelLabels[k]),
);
</script>
<template>
  <div class="source bg-muted p-3.5 rounded-lg">
    <div class="source-text flex items-baseline flex-wrap">
      <b>{{ protocol.protocol }}</b>
      <span>{{ requires }}</span>
    </div>
    <p v-if="locked && edit">
      已有设备使用该模板，采集规则已锁定。复制后可调整规则并测试连接。
    </p>
    <p v-else-if="protocol.kind === 'cnc'">{{ protocol.help }}</p>
    <p v-else-if="protocol.kind === 'photo'">
      型号和厂商必须与设备通过 IPP 报告的 MDL 和 MFG 一致。
    </p>
  </div>
  <template v-if="spec.options">
    <div
      v-for="section of protocol.sections"
      :key="section.label"
      class="block"
    >
      <h3>{{ section.label }}</h3>
      <div
        class="fields mt-3 grid gap-x-5 gap-y-3 grid-cols-2"
        :class="{ reading: !mutable }"
      >
        <label
          v-for="field of section.fields"
          :key="field.key"
          :data-option="field.key"
        >
          <span>{{ field.label }}</span>
          <strong v-if="!mutable">{{
            optionText(field, spec.options[field.key])
          }}</strong>
          <NativeSelect
            v-else-if="field.type === 'select'"
            v-model="spec.options[field.key]"
            :disabled="!available(field)"
            @change="sync(field.key)"
          >
            <option
              v-for="c in field.choices"
              :key="String(c.value)"
              :value="c.value"
            >
              {{ c.label }}
            </option>
          </NativeSelect>
          <input
            v-else-if="field.type === 'number'"
            type="number"
            v-model.number="spec.options[field.key]"
            :min="field.min"
            :max="field.max"
            required
          />
          <Input
            v-else
            type="text"
            :model-value="String(spec.options[field.key] ?? '')"
            @update:model-value="
              spec.options[field.key] = String($event).trim()
            "
            maxlength="48"
            required
          />
        </label>
      </div>
      <p v-if="edit && section.fields.some((f) => !available(f))">
        只有支持读数的 AMS 可以启用余量与温湿度。AMS Lite 不采信固定余量。
      </p>
    </div>
  </template>
  <div v-if="protocol.panels.length && spec.panels" class="block">
    <h3>详情页</h3>
    <div class="options flex items-center flex-wrap mt-3 text-sm" v-if="edit">
      <label v-for="key in protocol.panels" :key="key">
        <input
          type="checkbox"
          v-model="spec.panels"
          :value="key"
          :disabled="key === 'camera' && spec.options?.camera === 'none'"
        />{{ panelLabels[key] }}
      </label>
    </div>
    <div class="options flex items-center flex-wrap mt-3 text-sm" v-else>
      <span v-for="label of ['打印任务', ...destinations]" :key="label"
        ><Check />{{ label }}</span
      >
    </div>
    <p v-if="edit">面板只控制显示，已有任务与归档始终保留。</p>
  </div>
  <details v-if="spec.bindings" class="block">
    <summary>
      <TableProperties />打印数据映射
      <span>{{ protocol.bindings.length }} 项</span><ChevronDown />
    </summary>
    <p>从 MQTT 消息的 print 对象读取数值。填写一级字段名，未上报的值留空。</p>
    <div
      class="fields mt-3 grid gap-x-5 gap-y-3 grid-cols-2"
      :class="{ reading: !mutable }"
    >
      <label v-for="f in protocol.bindings" :key="f.key" :data-binding="f.key">
        <span>{{ f.label }}</span>
        <code v-if="!mutable">{{ spec.bindings[f.key] }}</code>
        <Input
          v-else
          v-model.trim="spec.bindings[f.key]"
          :placeholder="f.default"
          pattern="[A-Za-z][A-Za-z0-9_]{0,63}"
          maxlength="64"
          required
          spellcheck="false"
        />
      </label>
    </div>
  </details>
  <details class="block">
    <summary>
      <Link2 />协议规则 <span>由适配器处理</span><ChevronDown />
    </summary>
    <dl>
      <div v-for="[k, v] of protocol.rules" :key="k">
        <dt>{{ k }}</dt>
        <dd>{{ v }}</dd>
      </div>
    </dl>
  </details>
</template>
<style scoped>
.source {
  margin: 14px 0 4px;
}
.source-text {
  gap: 5px 16px;
  font-size: 13px;
  line-height: 1.55;
}
.source-text b {
  font-weight: 550;
  color: var(--accent-foreground);
}
.source-text span,
.fields span,
p,
dt,
summary span {
  color: var(--muted-foreground);
}
p {
  font-size: 13px;
  line-height: 1.6;
  margin: 8px 0 0;
}
.block {
  border-top: 1px solid var(--border);
  padding: 16px 0 3px;
  margin-top: 13px;
}
h3 {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  font-weight: 630;
  margin: 0;
}
.fields label {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
  font-size: 13px;
  line-height: 1.5;
}
.fields strong,
.fields code {
  font-weight: 500;
  color: var(--foreground);
  font-size: 14px;
  overflow-wrap: anywhere;
  white-space: normal;
  margin: 0;
}
.fields code {
  font:
    13px/1.6 ui-monospace,
    monospace;
}
.reading {
  margin-top: 10px;
  gap: 13px 24px;
}
.reading label {
  gap: 2px;
}
input:not([type="checkbox"]),
select {
  box-sizing: border-box;
  height: 40px;
  padding: 7px 9px;
  font-size: 14px;
  min-width: 0;
  width: 100%;
}
.options {
  gap: 10px 17px;
}
.options label,
.options span,
summary {
  display: flex;
  align-items: center;
  gap: 6px;
}
input[type="checkbox"] {
  accent-color: var(--accent-foreground);
  width: 16px;
  height: 16px;
  margin: 0;
}
.options span svg {
  color: var(--success);
}
.options svg,
summary svg {
  width: 16px;
  height: 16px;
  color: var(--accent-foreground);
  flex: none;
}
summary {
  font-size: 14px;
  font-weight: 580;
  cursor: pointer;
  gap: 8px;
  list-style: none;
  min-height: 24px;
}
summary::-webkit-details-marker {
  display: none;
}
summary span {
  font-size: 12px;
  font-weight: 400;
  margin-left: auto;
}
summary svg:last-child {
  color: var(--muted-foreground);
}
details[open] summary svg:last-child {
  transform: rotate(180deg);
}
details {
  padding-top: 13px !important;
}
dl {
  margin: 12px 0 0;
  display: grid;
  gap: 9px;
}
dl div {
  display: grid;
  grid-template-columns: 6em 1fr;
  gap: 10px;
  font-size: 13px;
  line-height: 1.55;
}
dd {
  margin: 0;
  overflow-wrap: anywhere;
}
@container (max-width:465px) {
  .fields {
    grid-template-columns: minmax(0, 1fr);
  }
  .reading {
    gap: 10px;
  }
  .reading label {
    flex-direction: row;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
  }
  .reading label span {
    flex-shrink: 0;
    max-width: 45%;
  }
  .reading label strong,
  .reading label code {
    text-align: right;
  }
  input:not([type="checkbox"]),
  select {
    font-size: 16px;
  }
  summary {
    flex-wrap: wrap;
    gap: 5px;
  }
  dl div {
    grid-template-columns: 1fr;
    gap: 1px;
  }
}
@media (prefers-reduced-motion: no-preference) {
  details[open] dl,
  details[open] .fields {
    animation: reveal-panel 0.19s ease-out;
  }
  summary svg:last-child {
    transition: transform 0.17s ease;
  }
}
</style>
