<script setup lang="ts">
import { ref } from "vue";
import { date } from "./taskDetails";
defineProps<{ stamp?: number | null; label: string }>();
const shown = ref(false);
</script>
<template>
  <button
    type="button"
    class="time-dot"
    :aria-label="label + ' ' + (stamp ? date(stamp) : '时间未知')"
    @mouseenter="shown = true"
    @mouseleave="shown = false"
    @focus="shown = true"
    @click="
      ($event.currentTarget as HTMLElement).focus({ preventScroll: true });
      shown = true;
    "
    @blur="shown = false"
    @keydown.esc.stop="shown = false"
  >
    <time v-if="shown" role="tooltip"
      >{{ label }} {{ stamp ? date(stamp) : "时间未知" }}</time
    >
  </button>
</template>
<style scoped>
.time-dot {
  position: absolute;
  left: -30px;
  top: 50%;
  transform: translateY(-50%);
  width: 30px;
  height: 30px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  z-index: 1;
}
.time-dot::before {
  content: "";
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--dot, var(--tone, var(--accent-foreground)));
  box-shadow: 0 0 0 3px var(--card);
}
.time-dot:hover::before,
.time-dot:focus-visible::before {
  box-shadow: 0 0 0 4px
    color-mix(in srgb, var(--dot, var(--accent-foreground)) 20%, var(--card));
}
time {
  position: absolute;
  left: 4px;
  bottom: 100%;
  white-space: nowrap;
  font-size: 12px;
  line-height: 18px;
  padding: 6px 10px;
  background: #152440;
  color: white;
  border-radius: 7px;
  box-shadow: 0 3px 10px #08163428;
  pointer-events: none;
  font-variant-numeric: tabular-nums;
}
time::before {
  content: "";
  position: absolute;
  top: 100%;
  left: 6px;
  border: 5px solid transparent;
  border-top-color: #152440;
}
</style>
