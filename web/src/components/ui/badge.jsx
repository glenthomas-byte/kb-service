import { cva } from "class-variance-authority"

import { cn } from "@/lib/utils"

const badgeVariants = cva(
  "inline-flex items-center rounded-md border px-1.5 py-0.5 font-mono text-[11px] font-medium transition-colors",
  {
    variants: {
      variant: {
        default: "border-transparent bg-primary text-primary-foreground",
        secondary: "border-transparent bg-secondary text-secondary-foreground",
        destructive: "border-destructive/60 text-destructive",
        outline: "text-muted-foreground",
        warning: "border-warning/60 text-warning",
        success: "border-success/60 text-success",
        info: "border-info/60 text-info",
        accent: "border-primary/60 text-primary",
      },
    },
    defaultVariants: { variant: "outline" },
  }
)

function Badge({ className, variant, ...props }) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />
}

export { Badge, badgeVariants }
