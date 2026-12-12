<script setup lang="ts">
defineProps<{
  system: {
    cpu: number;
    temperature: number | null;
    ram: number;
    memoryMB: number;
    disk: number;
    diskGB: number;
    uptime: number;
  };
}>();
</script>
<template>
  <div class="pi-status" aria-label="Raspberry Pi 状态">
    <div class="pi-heading">
      <b>Raspberry Pi</b>
      <span title="连续运行时间"
        >{{ Math.floor(system.uptime / 86400) }}天{{
          Math.floor(system.uptime / 3600) % 24
        }}小时</span
      >
      <em>{{
        system.temperature == null ? "—" : system.temperature + "°C"
      }}</em>
    </div>
    <div class="usage">
      <span
        >CPU <b>{{ system.cpu }}%</b></span
      >
      <span :title="'总容量 ' + system.memoryMB + ' MB'"
        >内存 <b>{{ system.ram }}%</b></span
      >
      <span :title="'总容量 ' + system.diskGB + ' GB'"
        >磁盘 <b>{{ system.disk }}%</b></span
      >
    </div>
  </div>
</template>
<style scoped>
.pi-status {
  background: #193d39;
  color: #b8d0c9;
  border-radius: 10px;
  padding: 10px 12px;
  font-size: 12px;
  line-height: 17px;
  font-variant-numeric: tabular-nums;
  container-type: inline-size;
}
.pi-heading,
.usage {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  white-space: nowrap;
}
b {
  color: #f0f8f5;
  font-weight: 500;
}
.pi-heading b {
  font-weight: 650;
  font-size: 13px;
}
.pi-heading span {
  font-size: 11px;
}
em {
  font-style: normal;
  font-weight: 550;
  color: #b9efc9;
}
.usage {
  margin-top: 5px;
}
@container (max-width: 220px) {
  .pi-heading b {
    font-size: 12px;
  }
  .usage {
    font-size: 11px;
  }
}
</style>
