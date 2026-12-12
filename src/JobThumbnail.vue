<script setup lang="ts">
import { onBeforeUnmount, ref } from "vue";
import PrinterArt from "./PrinterArt.vue";
defineProps<{ base: string; openFrame?: boolean }>();
const state = ref("loading");
let timer: number;
function failed() {
  state.value = "unavailable";
  timer = window.setTimeout(() => (state.value = "loading"), 60000);
}
onBeforeUnmount(() => clearTimeout(timer));
</script>
<template>
  <div class="thumbnail">
    <PrinterArt v-if="state !== 'ready'" :openFrame="openFrame" />
    <img
      v-if="state !== 'unavailable'"
      v-show="state === 'ready'"
      :src="base + '/cover'"
      alt="当前切片预览"
      @load="state = 'ready'"
      @error="failed"
    />
  </div>
</template>
<style scoped>
.thumbnail {
  flex: none;
  width: 33%;
  aspect-ratio: 1;
  max-height: 100px;
  align-self: center;
  position: relative;
}
.thumbnail img,
.thumbnail svg {
  width: 100%;
  height: 100%;
  object-fit: contain;
}
@media (prefers-reduced-motion: no-preference) {
  img {
    animation: expand-camera 0.3s ease-out;
    transition: transform 0.25s ease-out;
  }
  .device:hover img {
    transform: scale(1.06);
  }
}
</style>
