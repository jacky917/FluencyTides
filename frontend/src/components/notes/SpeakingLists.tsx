import { useState } from 'react'
import { Loader2, Plus, Trash2 } from 'lucide-react'
import { useNoteAction } from '../../hooks/useNoteAction'
import {
  NOT_DELETABLE,
  audioTargetKey,
  audioTargets,
  deletableEntries,
  deleteEntryParams,
  speakingSectionId,
  type DeletableEntry,
  type EntryGroup,
} from '../../lib/noteActions'
import type { GenericNoteDetail, HandlerInfo } from '../../types/api'
import { ConfirmDialog } from '../shared/ConfirmDialog'
import { Button } from '../ui/button'
import { AddAudioDialog } from './AddAudioDialog'

/** {@link SpeakingLists} 的 props。Props of {@link SpeakingLists}. */
interface SpeakingListsProps {
  handler: HandlerInfo
  note: GenericNoteDetail
}

/**
 * 口說卡的清單（錄音、參考範本、正面語音）：每一筆可以刪除（F6，先確認）；參考範本的每一筆旁邊可以加音檔，
 * 上方的「加音檔」可以選任何位置（含正面語音，F5）。刪除時帶上看到的那一筆，別處改過、序號位移時後端不刪；
 * 不是物件的舊資料不能在網頁刪。
 * The speaking card's lists: delete an entry, or add an audio clip.
 * @returns 區塊 JSX；這種卡片沒有這些動作時為 null。Section JSX, or null.
 */
export function SpeakingLists({ handler, note }: SpeakingListsProps) {
  const allGroups = deletableEntries(handler, note)
  // 空的清單不各佔一格（三語卡有七個），合併成一行說明
  const groups = allGroups.filter((group) => group.entries.length > 0 || group.error !== null)
  const emptyTitles = allGroups.filter((group) => !groups.includes(group)).map((group) => group.title)
  const targets = audioTargets(handler, note)
  const [adding, setAdding] = useState<string | null>(null)
  const [confirming, setConfirming] = useState<{ group: EntryGroup; entry: DeletableEntry & { expected: Record<string, unknown> } } | null>(null)
  const run = useNoteAction()
  if (allGroups.length === 0 && targets.length === 0) return null

  const remove = (group: EntryGroup, entry: DeletableEntry & { expected: Record<string, unknown> }) =>
    run.mutate({
      handlerName: handler.name,
      noteId: note.note_id,
      action: 'delete_entry',
      params: deleteEntryParams(group.field, entry.index, entry.expected),
      label: '刪除',
      success: `已刪除${group.title}的一筆`,
    })

  return (
    <div className="space-y-3">
      {targets.length > 0 && (
        <div className="flex justify-end">
          <Button size="sm" variant="outline" onClick={() => setAdding(targets[0].key)} disabled={run.isPending}>
            <Plus className="h-3.5 w-3.5" />
            加音檔
          </Button>
        </div>
      )}
      {emptyTitles.length > 0 && (
        <p className="text-xs text-muted-foreground">還沒有資料：{emptyTitles.join('、')}</p>
      )}
      {groups.map((group) => (
        <section key={group.field} id={speakingSectionId(group.field)} className="space-y-2 rounded-md border p-3"
          aria-label={group.title}>
          <div className="flex items-center gap-2">
            <h3 className="text-sm font-semibold">{group.title}</h3>
            <span className="text-xs text-muted-foreground">{group.entries.length} 筆 · {group.field}</span>
          </div>
          {group.error !== null && <p role="alert" className="text-sm text-destructive">資料格式壞了：{group.error}</p>}
          <ol className="space-y-1">
            {group.entries.map((entry) => {
              const { expected } = entry
              return (
              <li key={entry.index} className="flex items-center gap-2 rounded-md border bg-muted/20 px-2 py-1 text-sm">
                <span className="min-w-0 flex-1 truncate" title={entry.label}>{entry.index + 1}. {entry.label}</span>
                {targets.some((target) => target.key === audioTargetKey(group.field, entry.index)) && (
                  <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" disabled={run.isPending}
                    onClick={() => setAdding(audioTargetKey(group.field, entry.index))}>
                    加音檔
                  </Button>
                )}
                {expected === null ? (
                  <span className="text-xs text-muted-foreground" title={NOT_DELETABLE}>網頁不能刪</span>
                ) : (
                  <Button size="icon" variant="ghost" className="h-7 w-7 text-destructive" disabled={run.isPending}
                    aria-label={`刪除${group.title}第 ${entry.index + 1} 筆`}
                    onClick={() => setConfirming({ group, entry: { ...entry, expected } })}>
                    {run.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
                  </Button>
                )}
              </li>
              )
            })}
          </ol>
        </section>
      ))}
      {adding !== null && (
        <AddAudioDialog handlerName={handler.name} noteId={note.note_id} targets={targets} initialTarget={adding}
          onClose={() => setAdding(null)} />
      )}
      {confirming && (
        <ConfirmDialog
          title={`刪除${confirming.group.title}`}
          message={`確定要刪除這一筆嗎？此操作無法復原。\n${confirming.entry.label}`}
          confirmLabel="刪除"
          destructive
          onCancel={() => setConfirming(null)}
          onConfirm={() => {
            const { group, entry } = confirming
            setConfirming(null)
            remove(group, entry)
          }}
        />
      )}
    </div>
  )
}
