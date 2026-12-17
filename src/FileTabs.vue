<script setup lang="ts">
import { FolderOpen, Database, Trash2 } from "lucide-vue-next";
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
  <nav class="areas" aria-label="文件导航">
    <button
      v-for="tab in tabs"
      :key="tab.id"
      :aria-current="pane === tab.id ? 'page' : undefined"
      @click="$emit('select', tab.id)"
    >
      <component :is="tab.icon" />{{ tab.label }}
    </button>
  </nav>
</template>
<style scoped>
.areas,
.areas button {
  display: flex;
  align-items: center;
  gap: 7px;
}
.areas {
  gap: 20px;
  margin: -3px 0 19px;
  border-bottom: 1px solid var(--line);
  white-space: nowrap;
  overflow: auto;
  scrollbar-width: none;
}
.areas button {
  color: var(--sub);
  font-size: 14px;
  font-weight: 550;
  padding: 10px 4px 13px;
  border-bottom: 3px solid transparent;
}
.areas button[aria-current="page"],
.areas button:hover {
  color: var(--accent);
}
.areas button[aria-current="page"] {
  border-color: var(--accent);
}
.areas svg {
  width: 16px;
  height: 16px;
}

@media (max-width: 740px) {
  .areas {
    gap: 12px;
    margin: 0 0 14px;
  }
  .areas button {
    font-size: 13px;
    padding-inline: 2px;
    gap: 5px;
  }
}
@media (max-width: 390px) {
  .areas svg {
    display: none;
  }
}
</style>
