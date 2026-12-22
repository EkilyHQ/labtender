<script setup lang="ts">
import { computed } from "vue";
import {
  DatabaseBackup,
  ArrowRight,
  CircleCheck,
  TriangleAlert,
  CircleDashed,
} from "@lucide/vue";
import type { Receipt, SyncStatus } from "./topology";
const props = defineProps<{
  local: boolean;
  name: string;
  data?: SyncStatus;
  incoming?: Receipt;
  stale?: boolean;
}>();
const copies = computed(() =>
  props.local
    ? (props.data?.copies ?? [])
    : props.incoming
      ? [{ ...props.incoming, name: "本机", node: "local" }]
      : [],
);
const phases: Record<Receipt["phase"], string> = {
  pending: "等待同步",
  verifying: "核验中",
  syncing: "同步中",
  current: "已同步",
  space: "存储空间不足",
  error: "同步未完成",
  offline: "主机离线",
  unsupported: "对方版本不支持",
  disabled: "同步已关闭",
};
function phase(item: Receipt) {
  if (props.stale) return "上次记录";
  if (item.damaged) return "副本校验异常";
  return phases[item.phase] || "等待上报";
}
function warning(item: Receipt) {
  return item.damaged || item.phase === "error" || item.phase === "space";
}
function percent(copy: Receipt) {
  return copy.total
    ? Math.min(100, Math.floor((100 * (copy.done ?? 0)) / copy.total))
    : 0;
}
function bytes(value: number) {
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  const unit =
    value >= 1 ? Math.min(4, Math.floor(Math.log(value) / Math.log(1024))) : 0;
  return +(value / 1024 ** unit).toFixed(1) + " " + units[unit];
}
const date = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});
</script>
<template>
  <div
    role="region"
    class="replicas mt-5 text-xs text-muted-foreground tabular-nums"
    aria-label="数据同步"
  >
    <div class="sync-head">
      <h3><DatabaseBackup />数据同步</h3>
      <span v-if="data?.size != null"
        >{{ data.files }} 个 3MF · 共 {{ bytes(data.size) }}</span
      >
      <span v-else-if="data?.unavailable" class="problem"
        >暂时无法读取备份清单</span
      >
      <span v-else>尚未收到备份清单</span>
    </div>
    <div class="copies bg-muted">
      <div class="copy" v-for="c in copies" :key="c.node">
        <div class="line">
          <b
            >{{ local ? "本机" : name }}<ArrowRight aria-label="同步至" />{{
              c.name
            }}</b
          >
          <span
            class="phase"
            :class="{
              problem: warning(c),
              good:
                !stale && !warning(c) && c.phase === 'current' && c.recoverable,
            }"
          >
            <TriangleAlert v-if="warning(c)" />
            <CircleCheck
              v-else-if="!stale && c.phase === 'current' && c.recoverable"
            />
            <CircleDashed v-else />
            {{ phase(c)
            }}<span v-if="!stale && c.phase === 'syncing' && c.total"
              >{{ percent(c) }}%</span
            >
          </span>
        </div>
        <progress
          v-if="!stale && c.phase === 'syncing' && c.total"
          :aria-label="'同步到' + c.name"
          :max="c.total"
          :value="c.done || 0"
        />
        <div
          v-if="
            !stale &&
            c.phase === 'space' &&
            c.available != null &&
            c.required != null
          "
          class="capacity mt-1.5 text-2xs"
        >
          本次需 {{ bytes(c.required) }}，可用于副本 {{ bytes(c.available) }}。
        </div>
        <div class="secondary">
          <span v-if="!stale && c.phase === 'syncing' && c.total"
            >{{ bytes(c.done ?? 0) }} / {{ bytes(c.total) }}</span
          >
          <span v-if="c.lastSync"
            >上次同步 {{ date.format(c.lastSync * 1000) }}</span
          >
          <span v-if="c.versions">{{ c.versions }} 个版本</span>
          <span v-if="stale">恢复状态待确认</span>
          <span v-else-if="c.recoverable">{{
            c.damaged || c.phase !== "current" ? "已有版本可恢复" : "可恢复"
          }}</span>
          <span v-else-if="c.phase === 'offline' && local">恢复状态待确认</span>
          <span v-else-if="c.phase !== 'unsupported'">{{
            c.damaged ? "暂无可用副本" : "尚未确认完整副本"
          }}</span>
        </div>
      </div>
      <p v-if="!copies.length">
        {{
          local
            ? "配对另一台支持同步的主机后，会自动互存副本。"
            : "尚未收到同步状态。"
        }}
      </p>
    </div>
    <footer>
      <span v-if="local && data?.limit && data.used != null"
        >本机副本占用 {{ bytes(data.used) }} / {{ bytes(data.limit) }}</span
      >
      <span v-if="data?.size != null"
        >{{ data.private ? "配置已加密" : "不含私密配置" }} ·
        {{ data.photos ? data.photos + " 张清床照片" : "不含清床照片" }}</span
      >
    </footer>
  </div>
</template>
<style scoped>
.sync-head,
h3,
.line,
.phase,
b,
.secondary,
footer {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
}
.sync-head,
.line,
footer {
  justify-content: space-between;
}
h3,
b {
  color: var(--foreground);
  font-weight: 620;
  gap: 8px;
  margin: 0;
}
h3 {
  font-size: 15px;
}
svg {
  flex: none;
  width: 16px;
  height: 16px;
}
h3 svg {
  width: 18px;
  height: 18px;
  color: var(--accent-foreground);
}
b {
  font-size: 14px;
  min-width: 0;
  overflow-wrap: anywhere;
}
b svg {
  color: var(--muted-foreground);
}
.copies {
  margin: 11px 0 8px;
  border-radius: 13px;
  padding: 0 15px;
}
.copy,
p {
  margin: 0;
  padding: 13px 0;
}
.copy + .copy {
  border-top: 1px solid var(--border);
}
.phase {
  gap: 5px;
  font-weight: 600;
}
.good {
  color: var(--success);
}
.capacity,
.problem {
  color: var(--warning);
}
.secondary,
footer {
  font-size: 12px;
  line-height: 1.55;
}
.secondary:not(:empty) {
  margin-top: 6px;
}
.secondary {
  gap: 2px 14px;
}
progress {
  display: block;
  width: 100%;
  height: 6px;
  accent-color: var(--accent-foreground);
  background: var(--border);
  border: none;
  border-radius: 99px;
  overflow: hidden;
  margin: 10px 0;
}
progress::-webkit-progress-bar {
  background: var(--border);
}
progress::-webkit-progress-value {
  background: var(--accent-foreground);
  border-radius: 99px;
}
@container (max-width:440px) {
  .copies {
    padding: 0 12px;
  }
  footer {
    gap: 3px;
  }
}
</style>
