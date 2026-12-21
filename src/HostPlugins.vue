<script setup lang="ts">
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { ref, computed, onMounted, onBeforeUnmount } from "vue";
import {
  Boxes,
  Layers3,
  RefreshCw,
  BrainCircuit,
  ChartNoAxesCombined,
  ScanEye,
} from "@lucide/vue";
import type { HostPlugin, SharedHost } from "./topology";

const props = defineProps<{
  target?: { base: string; name: string };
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
const remote = ref<HostPlugin[]>();
const plugins = computed(() => (props.target ? remote.value : props.plugins));
const controller = new AbortController();
onBeforeUnmount(() => controller.abort());
onMounted(() => {
  if (props.target) change();
});
async function change(id?: string, action?: string) {
  if (busy.value) return;
  busy.value = true;
  issue.value = "";
  try {
    const response = await fetch(
      (props.target?.base ?? "/manage/") + "plugins",
      {
        cache: "no-store",
        ...(action
          ? {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                "X-Labtender": "manage",
              },
              body: JSON.stringify({ id, action }),
            }
          : {}),
        signal: AbortSignal.any([
          controller.signal,
          AbortSignal.timeout(12000),
        ]),
      },
    );
    if (props.target && [403, 404].includes(response.status))
      throw Error("请核对工作室成员身份，并确认目标主机和中继支持插件管理。");
    const data = await response.json();
    if (!response.ok || !Array.isArray(data))
      throw Error(
        typeof data.detail === "string" ? data.detail : "插件设置未保存",
      );
    if (props.target) remote.value = data;
    if (action) emit("changed");
  } catch (e) {
    if (props.target) remote.value = undefined;
    issue.value =
      e instanceof Error && e.name === "Error"
        ? e.message
        : action
          ? "无法确认插件设置，请刷新后核对。"
          : "暂时无法读取插件列表。";
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <Card
    as="section"
    size="panel"
    class="extensions rounded-lg"
    :class="{ remote: !!target }"
    :aria-label="plugins || target ? '主机插件' : '共享能力'"
  >
    <h3 class="row">
      <Boxes />{{ plugins || target ? "主机插件" : "共享能力" }}
      <Button
        variant="link"
        size="action"
        v-if="target"
        class="push"
        :disabled="busy"
        @click="change()"
        aria-label="刷新插件列表"
      >
        <RefreshCw />刷新
      </Button>
    </h3>
    <p v-if="target && !plugins && busy" role="status">正在读取插件…</p>
    <p v-else-if="target && plugins?.length === 0">此主机没有可管理的插件。</p>
    <p v-if="capabilities && !capabilities.length">
      这台主机没有启用共享插件。
    </p>
    <div v-for="c in capabilities" :key="c.id" class="row capability">
      <component :is="icon(c.capability)" />{{ c.name
      }}{{ c.capability === "slice" ? " · 切片" : "" }}
      <Badge
        variant="status"
        class="push badge"
        :data-tone="c.busy ? 'printing' : 'ready'"
        >{{ c.busy ? "忙碌" : "可用" }}</Badge
      >
    </div>
    <article v-for="plugin in plugins" :key="plugin.id">
      <div class="row plug flex-wrap gap-2.5">
        <span class="mark"><component :is="icon(plugin.capability)" /></span>
        <div>
          <b
            >{{ plugin.name
            }}{{ plugin.capability === "slice" ? " 切片" : "" }}</b
          >
          <div class="state text-2xs text-muted-foreground mt-0.5">
            v{{ plugin.version }} ·
            {{
              plugin.error
                ? "配置无法读取"
                : plugin.localOnly
                  ? target
                    ? "仅分析该主机归档"
                    : "仅分析本机归档"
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
        <Button
          :variant="plugin.enabled ? 'soft' : 'default'"
          class="ms-auto text-xs"
          :disabled="busy || plugin.busy || plugin.error"
          @click="change(plugin.id, plugin.enabled ? 'disable' : 'enable')"
        >
          {{ plugin.enabled ? "停用" : plugin.installed ? "启用" : "启用插件" }}
        </Button>
      </div>
      <p v-if="plugin.capability === 'bed-train'">
        空闲时为工作室训练模型，接收缩小的画面特征和标注。可在数据集页发起训练。
      </p>
      <p v-else-if="plugin.capability === 'bed-infer'">
        接收工作室模型，在{{
          target?.name || "本机"
        }}离线判断。请到数据集选择版本，开印仍需本人确认。
      </p>
      <p v-else-if="plugin.capability === 'filament-analysis'">
        启用后可接收配对主机的切片，分析耗材、冲刷、擦料塔和逐层用量。停用会暂停{{
          target?.name || "本机"
        }}的分析，移除配置后恢复为仅处理自身归档。
      </p>
      <p v-else-if="plugin.enabled && !plugin.available">
        请在{{ target?.name || "这台电脑" }}上安装 Bambu Studio
        和官方预设，再点「重新检测」。
      </p>
      <p v-else>
        在{{ target?.name || "本机" }}用已安装的 Bambu Studio 处理 3MF 工程和
        STL 模型。配对主机可以提交切片，完成后由你核对结果。
      </p>
      <div v-if="plugin.installed || plugin.localOnly" class="row actions mt-1">
        <Button
          variant="soft"
          v-if="plugin.localOnly"
          :disabled="busy || plugin.busy || plugin.error"
          @click="change(plugin.id, 'disable')"
        >
          {{ target ? "停用该主机分析" : "停用本机分析" }}
        </Button>
        <Button
          variant="link"
          size="action"
          v-else-if="plugin.enabled && plugin.capability === 'slice'"
          :disabled="busy || plugin.busy || plugin.error"
          @click="change(plugin.id, 'refresh')"
        >
          <RefreshCw />重新检测
        </Button>
        <Button
          variant="link"
          size="action"
          v-else-if="!plugin.enabled"
          :disabled="busy || plugin.busy || plugin.error"
          @click="change(plugin.id, 'remove')"
        >
          移除插件配置
        </Button>
      </div>
    </article>
    <p v-if="issue" role="alert">{{ issue }}</p>
  </Card>
</template>
<style scoped>
.extensions {
  margin: 0 0 var(--gap);
  padding: 15px 16px;
  box-shadow: none;
}
.extensions.remote article + article {
  border-top: 1px solid var(--border);
  padding-top: 12px;
}
h3 {
  font-size: 17px;
}
h3 svg,
.mark,
.capability svg {
  color: var(--accent-foreground);
}
article,
.capability {
  margin-top: 12px;
  font-size: 14px;
}
.mark {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border-radius: 10px;
  background: var(--accent);
}
p {
  font-size: 13px;
  color: var(--muted-foreground);
  line-height: 1.65;
  margin: 9px 0 0;
}
p[role="alert"] {
  color: var(--warning);
}
</style>
