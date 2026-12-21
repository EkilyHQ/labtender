<script setup lang="ts">
import type { TabsListProps } from "reka-ui";
import type { HTMLAttributes } from "vue";
import type { TabsListVariants } from ".";
import { reactiveOmit } from "@vueuse/core";
import { cn } from "@/lib/utils";
import { TabsList, TabsIndicator } from "reka-ui";
import { tabsListVariants } from ".";

const props = withDefaults(
  defineProps<
    TabsListProps & {
      class?: HTMLAttributes["class"];
      variant?: TabsListVariants["variant"];
    }
  >(),
  {
    variant: "default",
  },
);

const delegatedProps = reactiveOmit(props, "class", "variant");
</script>

<template>
  <TabsList
    data-slot="tabs-list"
    :data-variant="variant"
    v-bind="delegatedProps"
    :class="cn(tabsListVariants({ variant }), props.class)"
  >
    <slot />
    <TabsIndicator
      v-if="variant === 'line'"
      data-slot="tabs-indicator"
      class="absolute start-0 -bottom-px h-0.5 w-[var(--reka-tabs-indicator-size)] translate-x-[var(--reka-tabs-indicator-position)] rounded-full bg-accent-foreground motion-safe:transition-[width,translate] motion-safe:duration-200"
    />
  </TabsList>
</template>
