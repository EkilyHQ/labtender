import type { VariantProps } from "class-variance-authority";
import { cva } from "class-variance-authority";

export { default as Button } from "./Button.vue";

export const buttonVariants = cva(
  "group/button inline-flex shrink-0 items-center justify-center whitespace-nowrap rounded-md text-sm font-semibold transition-colors outline-none select-none focus-visible:ring-3 focus-visible:ring-ring/25 disabled:cursor-default disabled:opacity-55 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*=size-])]:size-4",
  {
    variants: {
      variant: {
        default:
          "bg-primary text-primary-foreground shadow-xs not-disabled:hover:bg-primary-hover",
        outline:
          "border border-input bg-card text-foreground shadow-xs hover:bg-muted",
        secondary:
          "bg-secondary text-muted-foreground enabled:hover:bg-border enabled:hover:text-foreground",
        soft: "bg-accent text-accent-foreground enabled:hover:bg-primary/20",
        ghost:
          "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
        destructive:
          "bg-destructive-soft text-destructive enabled:hover:bg-destructive/20",
        confirm:
          "bg-destructive text-destructive-foreground hover:enabled:bg-destructive/90",
        link: "text-accent-foreground underline-offset-4 hover:underline",
        navigation: "nav-tab",
        segment:
          "rounded-sm text-muted-foreground font-medium hover:bg-card aria-pressed:bg-card aria-pressed:text-accent-foreground aria-pressed:font-semibold aria-pressed:shadow-selected aria-pressed:disabled:opacity-100",
      },
      size: {
        default: "min-h-9 gap-1.5 px-3 py-1.5",
        xs: "min-h-6 gap-1 px-2 text-2xs",
        sm: "min-h-8 gap-1 px-2.5 text-xs",
        lg: "min-h-10 gap-2 px-4 py-2",
        icon: "size-9 rounded-full [&_svg:not([class*=size-])]:size-[18px]",
        "icon-sm": "size-8 rounded-full",
        "icon-lg": "size-10 rounded-full",
        inline: "gap-1.5",
        action: "min-h-9 gap-1.5 text-xs",
      },
    },
    defaultVariants: { variant: "default", size: "default" },
  },
);

export type ButtonVariants = VariantProps<typeof buttonVariants>;
