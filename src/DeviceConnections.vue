<script setup lang="ts">
import { Network } from "lucide-vue-next";
import type { Device } from "./devices";
defineProps<{ device: Device }>();
defineEmits<{ connect: [id: string] }>();
</script>
<template>
  <div
    v-if="device.connections"
    class="connections"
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
  flex-wrap: wrap;
  gap: 8px;
  padding: 11px 14px;
  margin-bottom: var(--gap);
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 16px;
  font-size: 13px;
}
.connections b {
  margin-right: 4px;
}
.connections svg {
  width: 16px;
  height: 16px;
  color: var(--accent);
}
.connections button {
  max-width: 100%;
  padding: 8px 11px;
  min-height: 36px;
  background: var(--panel);
  border-radius: 10px;
  overflow-wrap: anywhere;
  text-align: left;
}
.connections button[aria-pressed="true"] {
  color: var(--accent);
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 1px var(--accent);
}
.connections small,
.connections > span {
  color: var(--sub);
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
  background: var(--sub);
  border-radius: 50%;
}
.connections i.online {
  background: #14956e;
}
</style>
