<script setup lang="ts">
import { computed } from "vue";
import { Radio } from "lucide-vue-next";
import {
  discoveryText,
  type Definition,
  type DiscoveryRule,
} from "./templates";
const props = defineProps<{ spec: Definition; edit: boolean }>();
const emit = defineEmits<{ change: [value?: DiscoveryRule] }>();
const rule = computed(() => props.spec.discovery);
const method = computed(
  () =>
    ({
      bambu: "拓竹广播",
      ipp: "IPP 打印机",
      "udp-status": "UDP 广播",
      "http-json": "mDNS 服务",
    })[props.spec.driver],
);
function toggle() {
  if (rule.value) return emit("change");
  switch (props.spec.driver) {
    case "bambu":
    case "ipp":
      return emit("change", {
        method: props.spec.driver,
        models: props.spec.model ? [props.spec.model] : [],
      });
    case "udp-status":
      return emit("change", { method: "udp-status", namePrefix: "" });
    case "http-json":
      return emit("change", {
        method: "mdns",
        service: "_http._tcp",
        namePrefix: "",
      });
  }
}
function setModels(event: Event) {
  const raw = (event.target as HTMLInputElement).value;
  if (rule.value && "models" in rule.value)
    emit("change", { ...rule.value, models: raw.split(/[,，]/) });
}
</script>
<template>
  <div class="rule">
    <div class="head">
      <Radio aria-hidden="true" /><strong>局域网发现</strong>
      <span v-if="rule">{{ method }}</span>
      <span v-else>手动添加</span>
      <button
        v-if="edit"
        type="button"
        role="switch"
        aria-label="自动发现设备"
        :aria-checked="!!rule"
        @click="toggle"
      >
        <i />
      </button>
    </div>
    <p v-if="!edit && rule">{{ discoveryText(rule) }}</p>
    <template v-if="edit && rule">
      <template v-if="'models' in rule">
        <label
          >广播型号<input
            required
            maxlength="1164"
            :value="rule.models.join(',')"
            @input="setModels"
            :placeholder="
              rule.method === 'bambu'
                ? '例如 N2S, A1'
                : '例如 Princiao Smart 2 Pro'
            "
        /></label>
        <p>
          {{
            rule.method === "bambu"
              ? "匹配设备广播中的型号代码"
              : "匹配打印机的厂商和型号或产品名"
          }}，多个完整名称用逗号分隔。
        </p>
      </template>
      <template v-else>
        <div class="pair" :class="{ single: rule.method !== 'mdns' }">
          <label v-if="rule.method === 'mdns'"
            >mDNS 服务类型<input
              v-model.trim="rule.service"
              placeholder="_http._tcp"
              required
              maxlength="22"
          /></label>
          <label
            >名称前缀<input
              v-model.trim="rule.namePrefix"
              :required="
                rule.method === 'mdns' &&
                rule.service.toLowerCase() === '_http._tcp'
              "
              :placeholder="
                rule.method === 'mdns'
                  ? '例如 Studio Meter'
                  : '可选，例如 Makera'
              "
              maxlength="48"
          /></label>
        </div>
        <p>
          {{
            rule.method === "mdns"
              ? "按服务实例名开头的文字匹配。添加设备时可确认端口和只读路径。"
              : "按下方的广播列格式匹配。指定前缀可以缩小范围。"
          }}
        </p>
      </template>
    </template>
  </div>
</template>
<style scoped>
.rule {
  margin: 18px 0;
  padding: 14px 16px;
  border-radius: 12px;
  background: var(--panel);
  overflow-wrap: anywhere;
}
.head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 14px;
}
.head span,
p {
  font-size: 13px;
  color: var(--sub);
}
.head svg {
  color: var(--accent);
  width: 17px;
  height: 17px;
}
button {
  margin-inline-start: auto;
  width: 36px;
  height: 22px;
  background: var(--sub);
  border-radius: 14px;
  padding: 3px;
}
button[aria-checked="true"] {
  background: var(--accent);
}
button i {
  display: block;
  border-radius: 50%;
  background: white;
  width: 16px;
  height: 16px;
}
button[aria-checked="true"] i {
  transform: translateX(14px);
}
p {
  margin: 7px 0 0;
  line-height: 1.55;
}
label {
  display: grid;
  gap: 6px;
  min-width: 0;
  font-size: 13px;
  color: var(--ink);
  font-weight: 550;
  margin-top: 12px;
}
input {
  width: 100%;
  min-width: 0;
  padding: 9px 10px;
  font-size: 14px;
  font-weight: 400;
}
.pair {
  display: grid;
  gap: 0 12px;
  grid-template-columns: repeat(auto-fit, minmax(min(180px, 100%), 1fr));
}
.pair.single {
  display: block;
}
@media (prefers-reduced-motion: no-preference) {
  button i {
    transition: transform 0.18s;
  }
}
</style>
