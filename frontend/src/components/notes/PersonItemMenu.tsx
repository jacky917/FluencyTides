import { useState } from 'react'
import { Loader2, MoreHorizontal } from 'lucide-react'
import { useNoteAction } from '../../hooks/useNoteAction'
import { personItemMenu, type ItemMenuEntry, type MenuItem } from '../../lib/noteActions'
import type { JsonFieldSpec } from '../../types/api'
import { ConfirmDialog } from '../shared/ConfirmDialog'
import { Button } from '../ui/button'

/** {@link PersonItemMenu} 的 props。Props of {@link PersonItemMenu}. */
interface PersonItemMenuProps {
  handlerName: string
  noteId: number
  target: MenuItem
  spec: JsonFieldSpec
  /** 網頁能不能呼叫某個動作（`action_schemas`）。Whether an action is available. */
  available: (action: string) => boolean
  /** 「修改」「改時間」：跳到這一筆的表單，`focus` 是要聚焦的鍵（省略時是第一個）。Jumps to the item's form. */
  onEdit: (focus?: string) => void
  /** 「調整順序」：進入這個清單的排序模式。Enters the list's reorder mode. */
  onReorder?: () => void
  /** 清單有未儲存的修改：先不能用（動作會換掉這一欄的內容）。Disabled while the list has unsaved edits. */
  disabledReason?: string | null
  /** 一開始就展開（卡面長按這一筆時）。Starts open. */
  initiallyOpen?: boolean
}

/**
 * 人脈卡一筆的操作（F3）：「⋯」展開和 TG 長按一筆相同的選單（`personItemMenu`）。刪除與標成完成先確認；
 * 動作完成後編輯視窗換成回應的筆記。
 * The person card's per-item menu, the same as TG's long-press menu.
 * @returns 選單 JSX。Menu JSX.
 */
export function PersonItemMenu({
  handlerName,
  noteId,
  target,
  spec,
  available,
  onEdit,
  onReorder,
  disabledReason,
  initiallyOpen = false,
}: PersonItemMenuProps) {
  const [open, setOpen] = useState(initiallyOpen)
  const [confirming, setConfirming] = useState<Extract<ItemMenuEntry, { kind: 'action' }> | null>(null)
  const run = useNoteAction(() => setOpen(false))
  // 「調整順序」只在 target.reorderable 時出現（呼叫端有 onReorder 時才會設）
  const entries = personItemMenu(target, spec, available)
  if (entries.length === 0) return null

  const choose = (entry: ItemMenuEntry) => {
    if (entry.kind === 'edit') {
      setOpen(false)
      onEdit(entry.focus)
    } else if (entry.kind === 'reorder') {
      setOpen(false)
      onReorder?.()
    } else if (entry.confirm) {
      setConfirming(entry)
    } else {
      run.mutate({ handlerName, noteId, action: entry.action, params: entry.params, label: entry.label })
    }
  }

  return (
    <>
      <Button
        size="icon"
        variant="ghost"
        className="h-7 w-7"
        aria-label={`${target.title}第 ${target.index + 1} 筆的操作`}
        aria-expanded={open}
        title={disabledReason ?? undefined}
        disabled={Boolean(disabledReason) || run.isPending}
        onClick={() => setOpen((value) => !value)}
      >
        {run.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <MoreHorizontal className="h-3.5 w-3.5" />}
      </Button>
      {open && !disabledReason && (
        <div role="group" aria-label="這一筆的操作" className="order-last flex basis-full flex-wrap gap-1 pt-1">
          {entries.map((entry) => (
            <Button
              key={entry.key}
              size="sm"
              variant={entry.kind === 'action' && entry.confirm?.destructive ? 'destructive' : 'outline'}
              className="h-7 px-2 text-xs"
              disabled={run.isPending}
              onClick={() => choose(entry)}
            >
              {entry.label}
            </Button>
          ))}
        </div>
      )}
      {confirming?.confirm && (
        <ConfirmDialog
          title={confirming.confirm.title}
          message={confirming.confirm.message}
          confirmLabel={confirming.confirm.confirmLabel}
          destructive={confirming.confirm.destructive}
          onCancel={() => setConfirming(null)}
          onConfirm={() => {
            const entry = confirming
            setConfirming(null)
            run.mutate({ handlerName, noteId, action: entry.action, params: entry.params, label: entry.label })
          }}
        />
      )}
    </>
  )
}
