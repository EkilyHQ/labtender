<script setup lang="ts">
import { ref, watch } from "vue";
import { Spring, useMotionFrame } from "./spring";
const props = defineProps<{ open: boolean }>();
const emit = defineEmits<{ closed: [] }>();
const mounted = ref(props.open);
const amount = ref(+props.open);
const spring = new Spring(amount.value);
const motion = useMotionFrame((dt) => {
  const done = spring.step(+props.open, dt);
  amount.value = spring.value;
  if (done && !props.open) {
    mounted.value = false;
    emit("closed");
  }
  return done;
});
watch(
  () => props.open,
  (open) => {
    if (open) mounted.value = true;
    motion.start();
  },
);
</script>
<template>
  <div
    class="reveal"
    :inert="!open"
    :style="{ gridTemplateRows: amount + 'fr' }"
  >
    <div :class="{ moving: amount < 1 }"><slot v-if="mounted" /></div>
  </div>
</template>
<style scoped>
.reveal {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
}
.moving {
  min-height: 0;
  overflow: hidden;
}
</style>
