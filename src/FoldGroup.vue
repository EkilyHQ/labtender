<script setup lang="ts">
import { ChevronDown } from "@lucide/vue";
defineProps<{
  panel: string;
  name: string;
  count: number;
  unit: string;
  collapsed: boolean;
}>();
defineEmits<{ toggle: [] }>();
</script>
<template>
  <div role="region" :aria-label="name">
    <button
      class="toggle-group"
      :aria-expanded="!collapsed"
      :aria-controls="panel"
      @click="$emit('toggle')"
    >
      <ChevronDown aria-hidden="true" /><b>{{ name }}</b
      ><span>{{ count }} {{ unit }}</span>
    </button>
    <div class="fold overflow-hidden grid" :id="panel" :inert="collapsed">
      <div class="fold-content min-h-0"><slot /></div>
    </div>
  </div>
</template>
<style scoped>
.toggle-group {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 4px;
  cursor: pointer;
  color: var(--foreground);
  font-size: 15px;
  text-align: left;
  overflow-wrap: anywhere;
}

.toggle-group:hover {
  color: var(--accent-foreground);
}
.toggle-group span {
  white-space: nowrap;
  font-size: 12px;
  color: var(--muted-foreground);
}
.toggle-group svg {
  width: 16px;
  height: 16px;
}
.toggle-group[aria-expanded="false"] svg {
  transform: rotate(-90deg);
}
.fold {
  grid-template-rows: 1fr;
}
.fold[inert] {
  grid-template-rows: 0fr;
  opacity: 0;
  visibility: hidden;
}
@media (prefers-reduced-motion: no-preference) {
  .fold {
    transition:
      grid-template-rows 240ms cubic-bezier(0.32, 0, 0.2, 1),
      opacity 180ms,
      visibility 240ms;
  }
  .toggle-group svg {
    transition: transform 0.24s;
  }
}
</style>
