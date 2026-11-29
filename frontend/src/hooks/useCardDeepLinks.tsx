import { useCallback, useState, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { FluencyTidesAPI } from '../api/client'
import { AddAudioDialog } from '../components/notes/AddAudioDialog'
import { ConfirmDialog } from '../components/shared/ConfirmDialog'
import { FieldChooser } from '../components/notes/FieldChooser'
import { describeApiError } from '../lib/apiError'
import { parseDeepLink, planDeepLink, sectionFocus, type PlannedAction } from '../lib/deepLinks'
import { audioTargets, type NoteFocus } from '../lib/noteActions'
import type { GenericNoteDetail, HandlerInfo } from '../types/api'
import { useNoteAction } from './useNoteAction'

/** {@link useCardDeepLinks} 的參數。Options of {@link useCardDeepLinks}. */
interface CardDeepLinksOptions {
  /** 目前顯示的筆記 ID；null 時不處理。The note on screen. */
  noteId: number | null
  handlers: HandlerInfo[] | undefined
  /** 打開筆記欄位視窗並定位。Opens the fields dialog. */
  openFields: (focus: NoteFocus | null) => void
  /** 打開 AI 分析與話題。Opens the topics dialog. */
  openTopics: (noteId: number) => void
}

/** 等使用者回答的事。What is waiting for the user. */
type Pending =
  | { kind: 'confirm'; handlerName: string; noteId: number; request: PlannedAction }
  | { kind: 'choose-field'; title: string; fields: { name: string; title: string }[]; note: GenericNoteDetail }
  | { kind: 'add-audio'; handler: HandlerInfo; note: GenericNoteDetail; initialTarget: string }

/**
 * 卡面深連結在網頁的處理（P3，§7.3）：卡面 iframe 攔下名單內的連結後交給 `handle`，這裡讀最新的筆記、
 * 比對 Card_ID，再依 `planDeepLink` 呼叫 P2 的能力（編輯視窗定位、具名動作、加音檔、AI 話題）。
 * 回傳的 `element` 要畫在頁面上（確認視窗等）。
 * Handles the card faces' deep links on the web.
 * @returns `handle` 與要畫出的對話框。The handler and the dialogs to render.
 */
export function useCardDeepLinks({ noteId, handlers, openFields, openTopics }: CardDeepLinksOptions): {
  handle: (start: string) => void
  element: ReactNode
} {
  const queryClient = useQueryClient()
  const [pending, setPending] = useState<Pending | null>(null)
  const run = useNoteAction()

  const handle = useCallback(
    (start: string) => {
      const link = parseDeepLink(start)
      if (!link) {
        toast.error('網頁看不懂這個按鈕', { description: start })
        return
      }
      if (noteId === null) return
      void (async () => {
        let note: GenericNoteDetail
        try {
          // 卡面可能已經過時：一律讀最新的內容再判斷
          note = await queryClient.fetchQuery({
            queryKey: ['note', noteId],
            queryFn: () => FluencyTidesAPI.getNote(noteId),
            staleTime: 0,
          })
        } catch (error) {
          toast.error('讀不到這張卡片', { description: describeApiError(error).message })
          return
        }
        const handler = handlers?.find((item) => item.name === note.handler)
        const plan = planDeepLink(link, { note, handler })
        switch (plan.kind) {
          case 'fields':
            openFields(plan.focus)
            break
          case 'choose-field':
            setPending({
              kind: 'choose-field',
              title: plan.title,
              note,
              fields: plan.fields.map((name) => ({ name, title: handler?.json_field_specs?.[name]?.title ?? name })),
            })
            break
          case 'run':
            if (!note.handler) break
            if (plan.request.confirm) setPending({ kind: 'confirm', handlerName: note.handler, noteId, request: plan.request })
            else run.mutate({ handlerName: note.handler, noteId, ...plan.request })
            break
          case 'add-audio':
            if (handler) setPending({ kind: 'add-audio', handler, note, initialTarget: plan.initialTarget })
            break
          case 'topics':
            openTopics(noteId)
            break
          case 'error':
            toast.error('這個按鈕在這裡沒有作用', { description: plan.message })
            break
        }
      })()
    },
    [noteId, handlers, openFields, openTopics, queryClient, run],
  )

  const close = () => setPending(null)
  let element: ReactNode = null
  if (pending?.kind === 'confirm' && pending.request.confirm) {
    const { confirm } = pending.request
    element = (
      <ConfirmDialog
        title={confirm.title}
        message={confirm.message}
        confirmLabel={confirm.confirmLabel}
        destructive={confirm.destructive}
        onCancel={close}
        onConfirm={() => {
          close()
          run.mutate({ handlerName: pending.handlerName, noteId: pending.noteId, ...pending.request })
        }}
      />
    )
  } else if (pending?.kind === 'choose-field') {
    element = <FieldChooser title={pending.title} fields={pending.fields} onCancel={close} onChoose={(name) => {
      close()
      openFields(sectionFocus(name, pending.note.json_fields))
    }} />
  } else if (pending?.kind === 'add-audio') {
    element = (
      <AddAudioDialog
        handlerName={pending.handler.name}
        noteId={pending.note.note_id}
        targets={audioTargets(pending.handler, pending.note)}
        initialTarget={pending.initialTarget}
        onClose={close}
      />
    )
  }
  return { handle, element }
}
