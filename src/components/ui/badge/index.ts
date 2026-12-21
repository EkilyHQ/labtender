import type { VariantProps } from "class-variance-authority";
import { cva } from "class-variance-authority";

export { default as Badge } from "./Badge.vue";

export const badgeVariants = cva(
  "inline-flex w-fit max-w-full items-center justify-center gap-1.5 rounded-full px-2.5 py-1 text-2xs font-semibold leading-4 [overflow-wrap:anywhere] [&>svg]:size-3.5",
  {
    variants: {
      variant: {
        default: "bg-primary text-primary-foreground",
        secondary: "bg-accent text-accent-foreground",
        outline: "border border-border text-foreground",
        destructive: "bg-destructive-soft text-destructive",
        success: "bg-success-soft text-success",
        warning: "bg-warning-soft text-warning",
        status: "rounded-xl bg-tint text-tone",
      },
    },
    defaultVariants: { variant: "default" },
  },
);
export type BadgeVariants = VariantProps<typeof badgeVariants>;
