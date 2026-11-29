import { Eye, EyeOff, Loader2 } from 'lucide-react'
import { useNoteAction } from '../../hooks/useNoteAction'
import { toggleParams } from '../../lib/noteActions'
import type { CardToggleState } from '../../types/api'
import { Button } from '../ui/button'

/** {@link CardToggleButton} 的 props。Props of {@link CardToggleButton}. */
interface CardToggleButtonProps {
  handlerName: string
  noteId: number
  toggle: CardToggleState
  /** 按鈕上寫的動作：打開、關掉這個開關各叫什麼（例如「在卡面隱藏」「在卡面顯示」）。The two actions. */
  actions: { turnOn: string; turnOff: string }
  /** 先不能按的原因（例如欄位還有未儲存的修改）。Why it is disabled. */
  disabledReason?: string | null
}

/**
 * 一個卡面開關（F4、F7）：按鈕寫著按了會做什麼，按了以 `set_toggle` 切換。開關存在 Anki 標籤（tag）裡，
 * 由後端處理，網頁不知道標籤名稱。
 * A card-face switch, flipped with `set_toggle`; the button names what pressing it does.
 * @returns 按鈕 JSX。Button JSX.
 */
export function CardToggleButton({ handlerName, noteId, toggle, actions, disabledReason }: CardToggleButtonProps) {
  const run = useNoteAction()
  const label = toggle.on ? actions.turnOff : actions.turnOn
  return (
    <Button
      type="button"
      size="sm"
      variant="ghost"
      className="h-6 px-2 text-xs text-muted-foreground"
      aria-pressed={toggle.on}
      title={disabledReason ?? undefined}
      disabled={Boolean(disabledReason) || run.isPending}
      onClick={() =>
        run.mutate({
          handlerName,
          noteId,
          action: 'set_toggle',
          params: toggleParams(toggle),
          label,
          success: `已${label}`,
        })
      }
    >
      {run.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : toggle.on ? <Eye className="h-3 w-3" /> : <EyeOff className="h-3 w-3" />}
      {label}
    </Button>
  )
}
