<script setup lang="ts">
import { computed } from "vue";
const props = defineProps<{ label: string }>();
import MaterialSample from "./MaterialSample.vue";
// Legacy references may only have a colour name. Never recolour history from a live slot.
const colors: Record<string, string> = {
  黑色: "#222733",
  白色: "#fafafa",
  红色: "#d53239",
  灰色: "#92969e",
  蓝色: "#3677d9",
  绿色: "#26a36b",
  黄色: "#ffcf24",
  南瓜橙: "#ff9016",
  大理石: "#f7f3f0",
  橙色: "#ff8e38",
  紫色: "#8654cd",
  粉色: "#ef9db7",
};
const tint = computed(
  () =>
    props.label.match(/(?:^| · )(#[0-9a-f]{6})(?= · |$)/i)?.[1] ??
    props.label
      .split(" · ")
      .map((x) => colors[x])
      .find((c) => typeof c === "string") ??
    "",
);
</script>
<template>
  <MaterialSample class="thread-spool" :color="tint.slice(1)" />
</template>
