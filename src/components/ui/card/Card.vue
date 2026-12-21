<script setup lang="ts">
import type { HTMLAttributes } from "vue";
import { cn } from "@/lib/utils";

const props = withDefaults(
  defineProps<{
    class?: HTMLAttributes["class"];
    as?: "div" | "section" | "article" | "button";
    size?: "default" | "sm" | "panel";
  }>(),
  {
    as: "div",
    size: "default",
  },
);
</script>

<template>
  <component
    :is="as"
    data-slot="card"
    :data-size="size"
    :class="
      cn(
        'group/card surface',
        size === 'panel'
          ? 'p-[var(--panel-padding)]'
          : 'flex flex-col gap-5 py-6 text-sm data-[size=sm]:gap-4 data-[size=sm]:py-4',
        props.class,
      )
    "
  >
    <slot />
  </component>
</template>
