<script setup lang="ts">
import type { ProgressRootProps } from "reka-ui";
import type { HTMLAttributes } from "vue";
import { reactiveOmit } from "@vueuse/core";
import { cn } from "@/lib/utils";
import { ProgressIndicator, ProgressRoot } from "reka-ui";

const props = withDefaults(
  defineProps<ProgressRootProps & { class?: HTMLAttributes["class"] }>(),
  {
    modelValue: 0,
  },
);

const delegatedProps = reactiveOmit(props, "class");
</script>

<template>
  <ProgressRoot
    data-slot="progress"
    v-bind="delegatedProps"
    :class="
      cn(
        'relative block h-1.5 w-full overflow-hidden rounded-full bg-border',
        props.class,
      )
    "
  >
    <ProgressIndicator
      data-slot="progress-indicator"
      class="h-full rounded-[inherit] bg-tone motion-safe:transition-[width] motion-safe:duration-500"
      :style="{ width: ((modelValue ?? 0) / (max ?? 100)) * 100 + '%' }"
    />
  </ProgressRoot>
</template>
