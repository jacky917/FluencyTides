import * as React from "react"

import { cn } from "../../lib/utils"
import { FIELD_FOCUS } from "../../lib/interactionStyles"

/**
 * Input 元件的 Props，繼承原生 input 屬性。
 * Props for the Input component, extending native input attributes.
 */
export type InputProps = React.InputHTMLAttributes<HTMLInputElement>

/**
 * 樣式化的文字輸入框元件 (shadcn/ui 風格)。
 * Styled text input component (shadcn/ui style).
 */
const Input = React.forwardRef<HTMLInputElement, InputProps>(
  ({ className, type, ...props }, ref) => {
    return (
      <input
        type={type}
        className={cn(
          "flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm file:border-0 file:bg-transparent file:text-sm file:font-medium placeholder:text-muted-foreground disabled:cursor-not-allowed disabled:opacity-50",
          FIELD_FOCUS,
          className
        )}
        ref={ref}
        {...props}
      />
    )
  }
)
Input.displayName = "Input"

export { Input }
