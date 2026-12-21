<script setup lang="ts">
import { Network } from "@lucide/vue";
import type { Device } from "./devices";
defineProps<{ device: Device }>();
defineEmits<{ connect: [id: string] }>();
</script>
<template>
  <div
    v-if="device.connections"
    class="connections flex-wrap gap-2 mb-gutter bg-card border border-border text-xs"
    role="group"
    :aria-label="
      device.kind === '3d' || device.kind === 'photo'
        ? '打印机连接'
        : '设备连接'
    "
  >
    <b><Network />连接主机</b>
    <button
      v-for="c in device.connections"
      :key="c.id"
      :aria-pressed="c.id === device.id"
      @click="c.id !== device.id && $emit('connect', c.id)"
    >
      <i :class="{ online: c.online }" />
      {{ c.host }}{{ c.local ? " · 本机" : "" }}
      <small v-if="device.kind === '3d' && c.online">{{
        c.waiting == null ? "队列未知" : "排队 " + c.waiting
      }}</small>
      <small v-else>{{ c.online ? "在线" : "离线" }}</small>
    </button>
    <span v-if="device.kind === '3d'">各主机独立管理队列</span>
  </div>
</template>
<style scoped>
.connections,
.connections b,
.connections button {
  display: flex;
  align-items: center;
  gap: 7px;
}
.connections {
  padding: 11px 14px;
  border-radius: 16px;
}
.connections b {
  margin-right: 4px;
}
.connections svg {
  width: 16px;
  height: 16px;
  color: var(--accent-foreground);
}
.connections button {
  max-width: 100%;
  padding: 8px 11px;
  min-height: 36px;
  background: var(--muted);
  border-radius: 10px;
  overflow-wrap: anywhere;
  text-align: left;
}
.connections button[aria-pressed="true"] {
  color: var(--accent-foreground);
  background: var(--accent);
  box-shadow: inset 0 0 0 1px var(--accent-foreground);
}
.connections small,
.connections > span {
  color: var(--muted-foreground);
  font-size: 12px;
  flex: none;
}
.connections > span {
  margin-left: auto;
}
.connections i {
  flex: none;
  width: 7px;
  height: 7px;
  background: var(--muted-foreground);
  border-radius: 50%;
}
.connections i.online {
  background: #14956e;
}
</style>
