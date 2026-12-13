<script setup lang="ts">
import { ref } from "vue";
import { Expand } from "lucide-vue-next";
import CameraViewer from "./CameraViewer.vue";

defineProps<{ src: string; alt: string }>();
const emit = defineEmits<{ load: []; error: [] }>();
const viewer = ref<InstanceType<typeof CameraViewer>>();
const frame = ref<HTMLButtonElement>();
</script>

<template>
  <button
    class="bed-image"
    ref="frame"
    type="button"
    aria-label="放大打印板照片"
    @click="frame && viewer?.show(frame)"
  >
    <img :src="src" :alt="alt" @load="emit('load')" @error="emit('error')" />
    <Expand />
  </button>
  <CameraViewer ref="viewer" message="" aria-label="打印板照片">
    <img :src="src" alt="" />
  </CameraViewer>
</template>
<style scoped>
.bed-image {
  position: relative;
  display: block;
  padding: 0;
  width: 100%;
  overflow: hidden;
  background: #141f30;
  border-radius: 13px;
  cursor: zoom-in;
}
.bed-image img {
  display: block;
  width: 100%;
  max-height: 36dvh;
  object-fit: contain;
}
.bed-image svg {
  position: absolute;
  top: 9px;
  right: 9px;
  color: white;
  width: 30px;
  height: 30px;
  padding: 7px;
  background: #1118279e;
  border-radius: 50%;
}
</style>
