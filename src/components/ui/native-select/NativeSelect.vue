<script setup lang="ts">
import type { HTMLAttributes } from "vue";
import { useVModel } from "@vueuse/core";
import { cn } from "@/lib/utils";

// A single native element preserves platform pickers, numeric option values,
// and the change event target used to confirm settings before applying them.
type Value = string | number | boolean | null;
const props = defineProps<{
  modelValue?: Value;
  class?: HTMLAttributes["class"];
  size?: "sm" | "default";
}>();
const emit = defineEmits<{ "update:modelValue": [value: Value] }>();
const value = useVModel(props, "modelValue", emit);
</script>
<template>
  <select
    data-slot="native-select"
    v-model="value"
    :class="
      cn(
        'field-control truncate text-sm compact:text-base',
        props.size === 'sm' ? 'h-8 px-2 py-1' : 'px-3 py-2',
        props.class,
      )
    "
  >
    <slot />
  </select>
</template>
