<script setup lang="ts">
import { ref } from "vue";
import {
  Boxes,
  Layers3,
  RefreshCw,
  BrainCircuit,
  ChartNoAxesCombined,
  ScanEye,
} from "lucide-vue-next";
import type { HostPlugin, SharedHost } from "./topology";

defineProps<{
  plugins?: HostPlugin[];
  capabilities?: SharedHost["capabilities"];
}>();
const emit = defineEmits<{ changed: [] }>();
const icon = (kind: string) =>
  kind === "filament-analysis"
    ? ChartNoAxesCombined
    : kind === "bed-train"
      ? BrainCircuit
      : kind === "bed-infer"
        ? ScanEye
        : Layers3;
const busy = ref(false);
const issue = ref("");
async function change(id: string, action: string) {
  if (busy.value) return;
  busy.value = true;
  issue.value = "";
  try {
    const response = await fetch("/manage/plugins", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({ id, action }),
      signal: AbortSignal.timeout(12000),
    });
    const data = await response.json();
    if (!response.ok || !Array.isArray(data))
      throw Error(
        typeof data.detail === "string" ? data.detail : "插件设置未保存",
      );
    emit("changed");
  } catch (e) {
    issue.value =
      e instanceof Error && e.name === "Error"
        ? e.message
        : "无法确认插件设置，请刷新后核对。";
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <section class="extensions" :aria-label="plugins ? '主机插件' : '共享能力'">
    <h3 class="row"><Boxes />{{ plugins ? "主机插件" : "共享能力" }}</h3>
    <p v-if="capabilities && !capabilities.length">
      这台主机没有启用共享插件。
    </p>
    <div v-for="c in capabilities" :key="c.id" class="row capability">
      <component :is="icon(c.capability)" />{{ c.name
      }}{{ c.capability === "slice" ? " · 切片" : "" }}
      <span class="push badge" :data-tone="c.busy ? 'printing' : 'ready'">{{
        c.busy ? "忙碌" : "可用"
      }}</span>
    </div>
    <article v-for="plugin in plugins" :key="plugin.id">
      <div class="row plug">
        <span class="mark"><component :is="icon(plugin.capability)" /></span>
        <div>
          <b
            >{{ plugin.name
            }}{{ plugin.capability === "slice" ? " 切片" : "" }}</b
          >
          <div class="state">
            v{{ plugin.version }} ·
            {{
              plugin.error
                ? "配置无法读取"
                : plugin.localOnly
                  ? "仅分析本机归档"
                  : !plugin.installed
                    ? "未启用"
                    : !plugin.enabled
                      ? "已停用"
                      : !plugin.available
                        ? "未找到切片软件"
                        : plugin.busy
                          ? "忙碌"
                          : "可供工作室使用"
            }}
          </div>
        </div>
        <button
          class="push"
          :class="{ primary: !plugin.enabled }"
          :disabled="busy || plugin.busy || plugin.error"
          @click="change(plugin.id, plugin.enabled ? 'disable' : 'enable')"
        >
          {{ plugin.enabled ? "停用" : plugin.installed ? "启用" : "启用插件" }}
        </button>
      </div>
      <p v-if="plugin.capability === 'bed-train'">
        空闲时为工作室训练模型，接收缩小的画面特征和标注。可在数据集页发起训练。
      </p>
      <p v-else-if="plugin.capability === 'bed-infer'">
        接收工作室模型，在本机离线判断。请到数据集选择版本，开印仍需本人确认。
      </p>
      <p v-else-if="plugin.capability === 'filament-analysis'">
        启用后可接收配对主机的切片，分析耗材、冲刷、擦料塔和逐层用量。停用会暂停本机分析，移除配置可恢复仅处理本机归档。
      </p>
      <p v-else-if="plugin.enabled && !plugin.available">
        请在这台电脑上安装 Bambu Studio 和官方预设，再点「重新检测」。
      </p>
      <p v-else>
        在本机用已安装的 Bambu Studio 处理 3MF 工程和 STL
        模型。配对主机可以提交切片，完成后由你核对结果。
      </p>
      <div v-if="plugin.installed || plugin.localOnly" class="row actions">
        <button
          v-if="plugin.localOnly"
          :disabled="busy || plugin.busy"
          @click="change(plugin.id, 'disable')"
        >
          停用本机分析
        </button>
        <button
          v-else-if="plugin.enabled && plugin.capability === 'slice'"
          :disabled="busy || plugin.busy"
          @click="change(plugin.id, 'refresh')"
        >
          <RefreshCw />重新检测
        </button>
        <button
          v-else-if="!plugin.enabled"
          :disabled="busy"
          @click="change(plugin.id, 'remove')"
        >
          移除插件配置
        </button>
      </div>
    </article>
    <p v-if="issue" role="alert">{{ issue }}</p>
  </section>
</template>
<style scoped>
.extensions {
  margin: 0 0 var(--gap);
  padding: 15px 16px;
  box-shadow: none;
  border-radius: 12px;
}
h3 {
  font-size: 17px;
}
h3 svg,
.mark,
.capability svg {
  color: var(--accent);
}
article,
.capability {
  margin-top: 12px;
  font-size: 14px;
}
.plug {
  flex-wrap: wrap;
  gap: 10px;
}
.mark {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border-radius: 10px;
  background: var(--accent-soft);
}
.state {
  font-size: 12px;
  color: var(--sub);
  margin-top: 2px;
}
p {
  font-size: 13px;
  color: var(--sub);
  line-height: 1.65;
  margin: 9px 0 0;
}
p[role="alert"] {
  color: var(--alert);
}
button {
  font-size: 13px;
  font-weight: 600;
  min-height: 36px;
  display: flex;
  align-items: center;
  gap: 5px;
}
button svg {
  width: 15px;
  height: 15px;
}
button:not(.primary) {
  color: var(--accent);
}
button.primary {
  padding: 7px 14px;
}
.actions {
  margin-top: 4px;
}
</style>
