<script setup lang="ts">
import { ref } from "vue";
import type { Device } from "./devices";
import NodePanel from "./NodePanel.vue";
import AboutPanel from "./AboutPanel.vue";
import ThemePicker from "./ThemePicker.vue";
import Admin from "./Admin.vue";

defineProps<{ manage: boolean; devices: Device[]; demo?: boolean }>();
defineEmits<{ inspect: [id: string] }>();
const network = ref<InstanceType<typeof NodePanel>>();
</script>

<template>
  <Admin
    v-if="manage"
    embedded
    :live="devices"
    @inspect="$emit('inspect', $event)"
  />
  <template v-else>
    <div class="row title">
      <h1>选项</h1>
      <span class="muted">管理连接不可用</span>
    </div>
    <ThemePicker />
    <NodePanel
      ref="network"
      active
      :devices="devices.filter((d) => !d.meshNode)"
      @inspect="$emit('inspect', $event)"
    />
    <AboutPanel
      class="mt-gutter"
      :host="network?.localHost"
      :cached="network?.usingSnapshot"
      :demo="demo"
    />
  </template>
</template>
