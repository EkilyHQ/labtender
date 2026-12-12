<script setup lang="ts">
import { type Device, deviceTone, issue, neutral, status } from "./devices";
defineProps<{ device: Device }>();
</script>
<template>
  <span
    class="badge"
    :class="{ warn: issue(device), neutral: neutral(device) }"
    :data-tone="deviceTone(device)"
    :title="device.statusCode"
    ><i />{{ status(device) }}</span
  >
</template>
