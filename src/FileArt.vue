<script setup lang="ts">
import { File, FileBox } from "@lucide/vue";
import type { PrintFile, FileUse } from "./fileLibrary";
defineProps<{
  file: PrintFile;
  use: FileUse;
  base: string;
  plate: number;
  memory?: boolean;
  unavailable: Set<string>;
}>();
</script>
<template>
  <img
    v-if="
      !file.attachment &&
      base &&
      (!memory ||
        file.cachedOriginal ||
        file.cachedParts?.[plate]?.includes('cover') ||
        file.uses.some((u) => !u.device.startsWith('@'))) &&
      (!file.snapshotOnly ||
        file.cachedOriginal ||
        file.cachedParts?.[plate]?.includes('cover')) &&
      !(file.project && /\.stl$/i.test(use.filename)) &&
      !unavailable.has(base)
    "
    :key="base"
    :draggable="false"
    loading="lazy"
    decoding="async"
    alt=""
    :src="base + '/cover'"
    @error="unavailable.add(base)"
  />
  <File v-else-if="file.attachment" aria-hidden="true" />
  <FileBox v-else aria-hidden="true" />
</template>
