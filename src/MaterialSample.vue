<script setup lang="ts">
import { Palette, Spool } from "@lucide/vue";
defineProps<{ color?: string | null; ribbon?: boolean }>();
</script>
<template>
  <span
    class="sample flex items-center w-10 h-10 bg-background text-muted-foreground flex-none justify-center"
    :class="{ ribbon }"
    :style="color ? { '--spool': '#' + color } : {}"
    aria-hidden="true"
    ><Palette v-if="ribbon" /><Spool v-else-if="!color" /><span v-else
  /></span>
</template>
<style scoped>
.sample.ribbon {
  background: conic-gradient(
    #fa626c,
    #ffb734,
    #f4e15c,
    #37c58b,
    #28bdec,
    #6861ee,
    #e76ab2,
    #fa626c
  );
  color: white;
}
.sample.ribbon svg {
  width: 62%;
  height: 62%;
  filter: drop-shadow(0 1px 2px #16244b66);
}
.sample {
  border-radius: 50%;
}
.sample span {
  border-radius: 50%;
  width: 100%;
  height: 100%;
  background:
    radial-gradient(ellipse at 40% 12%, #ffffff47, transparent 65%),
    var(--spool);
  border: 1px solid #77809044;
  display: grid;
  place-items: center;
  box-shadow: inset 0 -3px 4px #0b163b20;
}
.sample span:after {
  content: "";
  width: 30%;
  height: 30%;
  border-radius: 50%;
  background: var(--card);
  border: 1px solid #6d819744;
  box-shadow:
    0 0 0 3px #ffffff38,
    0 0 0 4px #0000000d,
    0 0 0 6px #ffffff1c;
}
</style>
