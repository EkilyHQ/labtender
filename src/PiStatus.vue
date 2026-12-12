<script setup lang="ts">
import {
  CircuitBoard,
  Cpu,
  HardDrive,
  MemoryStick,
  Thermometer,
} from "lucide-vue-next";
import { computed } from "vue";
const props = defineProps<{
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
const meters = computed(() => [
  { label: "CPU", value: props.system.cpu, icon: Cpu },
  {
    label: "内存",
    value: props.system.ram,
    icon: MemoryStick,
    total: props.system.memoryMB + " MB",
  },
  {
    label: "磁盘",
    value: props.system.disk,
    icon: HardDrive,
    total: props.system.diskGB + " GB",
  },
]);
</script>
<template>
  <div class="pi-status" aria-label="Raspberry Pi 状态">
    <div class="status-top">
      <div class="board"><CircuitBoard /></div>
      <div>
        <b>Raspberry Pi</b>
        <div class="uptime">
          运行 {{ Math.floor(system.uptime / 86400) }} 天
          {{ Math.floor(system.uptime / 3600) % 24 }} 小时
        </div>
      </div>
      <span class="heat"><Thermometer />{{ system.temperature ?? "—" }}°C</span>
    </div>
    <div
      class="meter"
      v-for="item in meters"
      :key="item.label"
      :title="item.total ? '总容量 ' + item.total : undefined"
    >
      <component :is="item.icon" />{{ item.label }}
      <div class="bar"><div :style="{ width: item.value + '%' }" /></div>
      <span>{{ item.value }}%</span>
    </div>
  </div>
</template>
<style scoped>
.pi-status {
  background: linear-gradient(125deg, #224942, #173d39);
  color: #f3faf6;
  border: 1px solid #c3f3d62b;
  box-shadow: 0 4px 12px #071f1b14;
  border-radius: 15px;
  padding: 15px;
  container-type: inline-size;
  font-variant-numeric: tabular-nums;
}
.status-top,
.heat,
.board {
  display: flex;
  align-items: center;
}
.status-top {
  gap: 9px;
  margin-bottom: 14px;
  line-height: 1.3;
}
.board {
  background: #bcf7bf1c;
  color: #b9f7c3;
  border: 1px solid #b9f7c329;
  border-radius: 10px;
  width: 36px;
  height: 36px;
  justify-content: center;
}
.board svg {
  width: 22px;
  height: 22px;
}
.heat {
  gap: 2px;
  margin-left: auto;
  font-size: 12px;
  font-weight: 550;
  color: #cdf5c5;
}
.heat svg,
.meter svg {
  width: 14px;
  height: 14px;
}
.uptime {
  font-size: 11px;
  color: #b0cbc4;
  margin-top: 4px;
}
.meter {
  display: grid;
  align-items: center;
  grid-template-columns: 14px 30px minmax(0, 1fr) 45px;
  gap: 6px;
  margin-top: 8px;
  color: #c6ded7;
  font-size: 12px;
}
.meter span {
  text-align: right;
  color: #f1f8f5;
}
.bar {
  height: 5px;
  border-radius: 4px;
  background: #ffffff1c;
  overflow: hidden;
}
.bar div {
  background: #97e4bb;
  height: 100%;
  border-radius: 4px;
  transition: width 0.3s;
}
@container (max-width:212px) {
  .board {
    width: 29px;
    height: 30px;
  }
  .status-top {
    gap: 6px;
  }
  .status-top b {
    font-size: 13px;
  }
  .heat svg {
    display: none;
  }
}
</style>
