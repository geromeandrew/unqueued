import { cva } from "class-variance-authority"
import type { ComponentProps } from "react"
import { cn } from "./lib/utils"

const buttonVariants = cva(
  "inline-flex min-h-9 items-center justify-center gap-2 rounded-md px-3 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700 disabled:pointer-events-none disabled:opacity-50",
  {
    variants: {
      variant: {
        default: "bg-blue-800 text-white hover:bg-blue-900",
        outline: "border border-slate-300 bg-white hover:bg-slate-100",
      },
    },
    defaultVariants: { variant: "default" },
  },
)

export function Button({ className, variant, ...props }: ComponentProps<"button"> & {
  variant?: "default" | "outline"
}) {
  return <button className={cn(buttonVariants({ variant }), className)} {...props} />
}
