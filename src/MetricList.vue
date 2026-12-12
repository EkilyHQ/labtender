<script setup lang="ts">
import { formatReading, type Reading } from "./templates";
defineProps<{ items: Reading[]; compact?: boolean }>();
</script>
<template>
  <div class="readings" :class="{ compact }">
    <div v-for="m in items" :key="m.label">
      <span>{{ m.label }}</span>
      <strong :class="{ empty: m.value == null }">{{
        formatReading(m)
      }}</strong>
    </div>
  </div>
</template>
<style scoped>
.readings {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 128px), 1fr));
  gap: 16px;
  min-width: 0;
}
.readings > div {
  min-width: 0;
  display: grid;
  align-content: start;
  gap: 6px;
  overflow-wrap: anywhere;
}
.readings span,
.empty {
  color: var(--sub);
  font-size: 13px;
}
strong {
  font-size: clamp(18px, 2vw, 24px);
  white-space: normal;
  font-weight: 600;
  line-height: 1.25;
}
.compact {
  margin-top: auto;
  grid-template-columns: repeat(auto-fit, minmax(72px, 1fr));
  gap: 10px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
}
.compact strong {
  font-size: 18px;
}
</style>
