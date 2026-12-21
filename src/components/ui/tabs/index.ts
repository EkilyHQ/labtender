import type { VariantProps } from "class-variance-authority";
import { cva } from "class-variance-authority";

export { default as Tabs } from "./Tabs.vue";
export { default as TabsContent } from "./TabsContent.vue";
export { default as TabsList } from "./TabsList.vue";
export { default as TabsTrigger } from "./TabsTrigger.vue";

export const tabsListVariants = cva(
  "group/tabs-list flex min-w-0 items-center text-muted-foreground",
  {
    variants: {
      variant: {
        default: "w-fit gap-1 rounded-lg bg-muted p-1",
        line: "nav-tabs overflow-x-clip",
      },
    },
    defaultVariants: { variant: "default" },
  },
);
export type TabsListVariants = VariantProps<typeof tabsListVariants>;
