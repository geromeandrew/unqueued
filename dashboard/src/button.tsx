import { cva } from "class-variance-authority"
import { clsx } from "clsx"
import type { ComponentProps } from "react"
import { twMerge } from "tailwind-merge"

const buttonVariants = cva(
  "inline-flex min-h-9 items-center justify-center gap-2 rounded-md px-3 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-700 disabled:pointer-events-none disabled:opacity-50",
  {
    variants: {
      variant: {
        default: "bg-teal-800 text-white hover:bg-teal-900",
        outline: "border border-stone-300 bg-white hover:bg-stone-100",
      },
    },
    defaultVariants: { variant: "default" },
  },
)

export function Button({ className, variant, ...props }: ComponentProps<"button"> & {
  variant?: "default" | "outline"
}) {
  return <button className={twMerge(clsx(buttonVariants({ variant }), className))} {...props} />
}
