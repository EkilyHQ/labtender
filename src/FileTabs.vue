<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { FolderOpen, Database, Trash2 } from "@lucide/vue";
import type { Pane } from "./fileFolders";
type Area = Pane | "dataset";
defineProps<{ pane: Area }>();
defineEmits<{ select: [area: Area] }>();
const tabs = [
  { id: "studio", icon: FolderOpen, label: "工作室文件" },
  { id: "dataset", icon: Database, label: "数据集" },
  { id: "trash", icon: Trash2, label: "回收站" },
] as const;
</script>
<template>
  <nav class="nav-tabs" aria-label="文件导航">
    <Button
      variant="navigation"
      size="inline"
      v-for="tab in tabs"
      :key="tab.id"
      :aria-current="pane === tab.id ? 'page' : undefined"
      @click="$emit('select', tab.id)"
    >
      <component :is="tab.icon" />{{ tab.label }}
    </Button>
  </nav>
</template>
