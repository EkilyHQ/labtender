<script setup lang="ts">
import { ref } from "vue";
import { FileBox, ImagePlus, Replace } from "@lucide/vue";

defineProps<{
  photo?: boolean;
  model?: boolean;
  unified?: boolean;
  replace?: boolean;
}>();
const emit = defineEmits<{ file: [file: File] }>();
const drag = ref(false);
function pick(input: HTMLInputElement) {
  const file = input.files?.[0];
  input.value = "";
  if (file) emit("file", file);
}
function drop(event: DragEvent) {
  drag.value = false;
  const files = event.dataTransfer?.files;
  if (files?.length === 1) emit("file", files[0]);
}
</script>
<template>
  <label
    class="upload"
    :class="{ drag, replace }"
    @dragover.prevent="drag = true"
    @dragleave="drag = false"
    @drop.prevent="drop"
  >
    <input
      type="file"
      :accept="
        photo
          ? 'image/jpeg,image/png,image/webp'
          : model || unified
            ? '.3mf,.stl'
            : '.3mf'
      "
      :aria-label="
        photo ? '选择照片' : model ? '选择模型文件' : '选择 3MF 文件'
      "
      @change="pick($event.target as HTMLInputElement)"
    />
    <template v-if="replace"><Replace aria-hidden="true" />重新选择</template>
    <template v-else>
      <span
        class="mark grid place-items-center w-11.5 h-11.5 rounded-lg bg-accent"
        ><ImagePlus v-if="photo" /><FileBox v-else
      /></span>
      <strong>{{
        photo
          ? "选择照片"
          : unified
            ? "选择文件或拖到这里"
            : model
              ? "选择模型文件"
              : "选择已切片的 3MF 文件"
      }}</strong>
      <span class="detail text-xs text-muted-foreground">{{
        photo
          ? "JPEG、PNG 或 WebP · 最大 24 MiB"
          : unified
            ? "3MF 工程、已切片的 3MF 或 STL · 最大 24 MiB"
            : model
              ? "STL 或未切片的 3MF 工程 · 最大 24 MiB"
              : "支持 .gcode.3mf 和已切片的 .3mf · 最大 24 MiB"
      }}</span>
    </template>
  </label>
</template>
<style scoped>
.upload {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 7px;
  color: var(--accent-foreground);
  border: 1px dashed var(--ring);
  background: var(--muted);
  border-radius: 16px;
  padding: 28px 12px;
  cursor: pointer;
  text-align: center;
}
.upload.drag,
.upload:hover {
  background: var(--accent);
}
.upload:focus-within {
  outline: 2px solid var(--accent-foreground);
  outline-offset: -2px;
}
input {
  position: absolute;
  inset: 0;
  opacity: 0;
  width: 100%;
  height: 100%;
  cursor: pointer;
}
input::file-selector-button {
  cursor: pointer;
}
.mark {
  margin-bottom: 5px;
}
.mark svg {
  width: 24px;
  height: 24px;
}
strong {
  font-size: 16px;
}
.replace {
  flex-direction: row;
  padding: 6px 8px;
  gap: 5px;
  background: transparent;
  border: 0;
  border-radius: 8px;
  font-weight: 550;
  font-size: 13px;
  white-space: nowrap;
}
.replace svg {
  width: 15px;
  height: 15px;
}
</style>
