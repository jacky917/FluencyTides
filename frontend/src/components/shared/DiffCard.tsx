/**
 * 一項變更的對照卡片，用 GitHub 的 diff 樣式：新增是一條綠色 +，刪除是一條紅色 −，修改是一條 − 加一條 +
 * （改之前、改之後）。劃掉一筆也算修改：− 原本的一筆、+ 劃掉後的同一筆。
 *
 * 卡片左邊一欄放勾選框等控制項，跨過整張卡片：修改的兩條是同一項變更，一起勾、一起寫入。下面可以接控制項
 * （例如取代或接在後面）與一段說明（例如 AI 的依據）。顏色是 `index.css` 的 `--diff-*`，兩種主題各一組。
 *
 * 紅綠底色要克制：只有唯讀的一小段文字（刪掉的、改之前的、劃掉後的）才上底色。可以編輯的 + 那一條（表單）
 * 只留左邊的色條與符號，輸入框和選單維持一般的樣子；控制項放在兩條下面，不上色。
 *
 * A change shown GitHub-style: an addition is a green + line, a removal a red − line, and a modification
 * a − line followed by a + line. The control column spans the card, so both lines of a modification are
 * one change.
 */

import type { ReactNode } from 'react'
import { type DiffChange, diffChange } from '../../lib/diffChange'
import { cn } from '../../lib/utils'

/** 每種變更的兩條，給螢幕閱讀器讀的名稱。Screen-reader names of the lines. */
const LINE_NAMES: Record<DiffChange, { removed: string; added: string }> = {
  add: { removed: '', added: '新增' },
  remove: { removed: '刪除', added: '' },
  modify: { removed: '修改前', added: '修改後' },
}

/** {@link DiffLine} 的 props。Props of {@link DiffLine}. */
interface DiffLineProps {
  sign: '+' | '−'
  /** 給螢幕閱讀器的名稱（符號本身不讀）。The line's name for screen readers. */
  name: string
  /** 內容是表單：不上底色，文字維持一般顏色。Whether the content is a form (no tint). */
  editable?: boolean
  children: ReactNode
}

/**
 * 一條 + 或 −。One + or − line.
 *
 * 唯讀的文字整條上淡淡的底色、文字跟著用綠或紅；表單（`editable`）只有色條與符號上色。
 * Read-only text is tinted; a form keeps only the coloured bar and sign.
 * @param props - 見 {@link DiffLineProps}。See {@link DiffLineProps}.
 * @returns 一條的 JSX。The line.
 */
function DiffLine({ sign, name, editable = false, children }: DiffLineProps) {
  const add = sign === '+'
  return (
    <div
      className={cn(
        'flex min-w-0 items-start gap-2.5 border-l-[3px] px-3 py-2',
        add ? 'border-diff-add-border' : 'border-diff-remove-border',
        !editable && (add ? 'bg-diff-add text-diff-add-foreground' : 'bg-diff-remove text-diff-remove-foreground'),
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          'w-3 shrink-0 text-center font-mono text-base leading-6 font-semibold',
          add ? 'text-diff-add-foreground' : 'text-diff-remove-foreground',
        )}
      >
        {sign}
      </span>
      <span className="sr-only">{name}：</span>
      <div className="min-w-0 flex-1 text-sm leading-6 [overflow-wrap:anywhere]">{children}</div>
    </div>
  )
}

/** {@link DiffCard} 的 props。Props of {@link DiffCard}. */
export interface DiffCardProps {
  /** − 那一條：刪除的、或改之前的內容。The removed side. */
  removed?: ReactNode
  /** + 那一條：新增的、或改之後的內容（可以是表單）。The added side; may be a form. */
  added?: ReactNode
  /** + 那一條是表單（不上底色）。Whether the added side is a form. */
  addedEditable?: boolean
  /** 兩條下面的控制項（例如取代或接在後面），不上色。Controls below the lines, untinted. */
  controls?: ReactNode
  /** 左邊一欄的控制項（勾選框）。The control column, usually a checkbox. */
  control?: ReactNode
  /** 卡片下方的說明（依據、已存、錯誤）。Notes below the lines. */
  footer?: ReactNode
  /** 沒有勾選、已經寫入等時候淡一點。Whether to dim the card. */
  dimmed?: boolean
  /** 有錯誤時框改成紅色。Whether to show the error border. */
  invalid?: boolean
  className?: string
}

/**
 * 一項變更的卡片。A change card.
 * @param props - 見 {@link DiffCardProps}。See {@link DiffCardProps}.
 * @returns 卡片 JSX；兩邊都沒有內容時為 null。The card, or null when there is nothing to show.
 */
export function DiffCard({
  removed,
  added,
  addedEditable = false,
  controls,
  control,
  footer,
  dimmed = false,
  invalid = false,
  className,
}: DiffCardProps) {
  const change = diffChange(removed, added)
  if (!change) return null
  const names = LINE_NAMES[change]
  return (
    <div
      data-diff={change}
      className={cn(
        '@container flex overflow-hidden rounded-md border bg-card transition-opacity',
        invalid ? 'border-destructive/60' : 'border-border',
        dimmed && 'opacity-60',
        className,
      )}
    >
      {control && <div className="flex w-10 shrink-0 justify-center border-r pt-2.5">{control}</div>}
      <div className="min-w-0 flex-1">
        {change !== 'add' && (
          <DiffLine sign="−" name={names.removed}>
            {removed}
          </DiffLine>
        )}
        {change !== 'remove' && (
          <DiffLine sign="+" name={names.added} editable={addedEditable}>
            {added}
          </DiffLine>
        )}
        {controls && <div className="px-3 pt-2 pl-[2.375rem] last:pb-2">{controls}</div>}
        {footer && <div className="space-y-1 px-3 py-2 pl-[2.375rem]">{footer}</div>}
      </div>
    </div>
  )
}
