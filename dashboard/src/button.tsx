import type { ComponentProps } from "react"

export function Button({ className, variant = "default", ...props }: ComponentProps<"button"> & {
  variant?: "default" | "outline"
}) {
  const classes = ["control", `control-${variant}`, className].filter(Boolean).join(" ")
  return <button className={classes} {...props} />
}
