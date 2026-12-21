<script setup lang="ts">
import { Badge } from "@/components/ui/badge";
import { type Device, deviceTone, issue, neutral, status } from "./devices";
defineProps<{ device: Device }>();
</script>
<template>
  <Badge
    variant="status"
    class="badge"
    :class="{ warn: issue(device), neutral: neutral(device) }"
    :data-tone="deviceTone(device)"
    :title="device.statusCode"
    ><i />{{ status(device) }}</Badge
  >
</template>
