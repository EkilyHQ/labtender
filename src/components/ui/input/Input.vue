<script setup lang="ts">
import { useTemplateRef, type HTMLAttributes } from "vue";
import { useVModel } from "@vueuse/core";
import { cn } from "@/lib/utils";

const props = defineProps<{
  embedded?: boolean;
  defaultValue?: string | number;
  modelValue?: string | number;
  modelModifiers?: { trim?: boolean; number?: boolean };
  class?: HTMLAttributes["class"];
}>();

const emits = defineEmits<{
  (e: "update:modelValue", payload: string | number): void;
}>();

const modelValue = useVModel(props, "modelValue", emits, {
  defaultValue: props.defaultValue,
});
const field = useTemplateRef<HTMLInputElement>("field");
defineExpose({
  focus: (options?: FocusOptions) => field.value?.focus(options),
  select: () => field.value?.select(),
});
</script>

<template>
  <input
    ref="field"
    v-model="modelValue"
    data-slot="input"
    :class="
      cn(
        'w-full min-w-0 text-sm compact:text-base',
        embedded
          ? 'border-0 bg-transparent p-0 shadow-none outline-none focus-visible:ring-0'
          : 'field-control h-9 px-3 py-1.5',
        props.class,
      )
    "
  />
</template>
