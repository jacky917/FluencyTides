import { useRef, type KeyboardEvent } from 'react'
import { Monitor, Moon, Sun, type LucideIcon } from 'lucide-react'
import { useTheme } from '../../hooks/useTheme'
import type { ThemeChoice } from '../../lib/theme'
import { cn } from '../../lib/utils'

/** 一個選項。One option. */
interface ThemeOption {
  value: ThemeChoice
  label: string
  icon: LucideIcon
}

/** 頂端列：只有亮色、暗色（選過就不再跟系統；要回去在偏好設定頁）。The header's two options. */
const HEADER_OPTIONS: readonly ThemeOption[] = [
  { value: 'light', label: '亮色', icon: Sun },
  { value: 'dark', label: '暗色', icon: Moon },
]

/** 偏好設定頁：多一個「跟著系統」。The preferences page adds "follow the system". */
const FULL_OPTIONS: readonly ThemeOption[] = [
  { value: 'system', label: '跟著系統', icon: Monitor },
  ...HEADER_OPTIONS,
]

/**
 * 主題切換（計畫書 D4）：分段按鈕，一次點擊直接切換，選中那顆是淡藍底。
 *
 * - `header`（頂端列）：亮色、暗色兩顆，標示的是目前畫面的主題（跟著系統時也標得出來）；手機寬度只剩圖示，
 *   名稱放在 `aria-label`、`title`。
 * - `full`（偏好設定頁）：跟著系統、亮色、暗色，標示的是使用者的選擇，一律顯示文字。
 *
 * 用 `role="radiogroup"`：Tab 只停在選中那顆，左右方向鍵切換（和原生 radio 一樣）。
 *
 * Theme switch: segmented buttons, one click to switch. `header` shows light/dark (the theme
 * in effect), `full` adds "follow the system" and shows the stored choice.
 * @param props.variant - 版型。The layout.
 * @param props.className - 外層的 class。Classes for the group.
 * @returns 切換按鈕 JSX。The switch JSX.
 */
export function ThemeSwitch({ variant, className }: { variant: 'header' | 'full'; className?: string }) {
  const { choice, theme, setChoice } = useTheme()
  const options = variant === 'header' ? HEADER_OPTIONS : FULL_OPTIONS
  const current: ThemeChoice = variant === 'header' ? theme : choice
  const buttons = useRef<(HTMLButtonElement | null)[]>([])

  const onKeyDown = (event: KeyboardEvent, index: number) => {
    const step = event.key === 'ArrowRight' || event.key === 'ArrowDown' ? 1 : event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1 : 0
    if (!step) return
    event.preventDefault()
    const next = (index + step + options.length) % options.length
    setChoice(options[next].value)
    buttons.current[next]?.focus()
  }

  return (
    <div
      role="radiogroup"
      aria-label="外觀主題"
      className={cn('inline-flex shrink-0 items-center gap-0.5 rounded-md border bg-background p-0.5', className)}
    >
      {options.map((option, index) => {
        const checked = option.value === current
        const Icon = option.icon
        return (
          <button
            key={option.value}
            ref={(el) => {
              buttons.current[index] = el
            }}
            type="button"
            role="radio"
            aria-checked={checked}
            aria-label={option.label}
            title={option.label}
            tabIndex={checked ? 0 : -1}
            onClick={() => setChoice(option.value)}
            onKeyDown={(event) => onKeyDown(event, index)}
            className={cn(
              'inline-flex h-7 items-center justify-center gap-1.5 rounded px-2 text-sm text-muted-foreground transition-colors',
              'hover:bg-tint hover:text-tint-foreground aria-checked:bg-tint aria-checked:font-medium aria-checked:text-tint-foreground',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring',
              'pointer-coarse:h-9 pointer-coarse:min-w-9',
            )}
          >
            <Icon className="h-4 w-4 shrink-0" aria-hidden />
            {/* 頂端列在手機寬度只剩圖示 */}
            <span className={cn(variant === 'header' && 'max-sm:hidden')}>{option.label}</span>
          </button>
        )
      })}
    </div>
  )
}
