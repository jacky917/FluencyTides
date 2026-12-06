import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { FluencyTidesAPI } from '../api/client'
import { AddAudioDialog } from '../components/notes/AddAudioDialog'
import { AudioMenuDialog } from '../components/notes/AudioMenuDialog'
import { TtsAudioDialog } from '../components/notes/TtsAudioDialog'
import { ConfirmDialog } from '../components/shared/ConfirmDialog'
import { FieldChooser } from '../components/notes/FieldChooser'
import { describeApiError, isBackendError, retryTransient } from '../lib/apiError'
import { parseDeepLink, planDeepLink, sectionFocus, type AudioMenu, type PlannedAction } from '../lib/deepLinks'
import { audioTargets, type ActionConfirm, type NoteFocus } from '../lib/noteActions'
import type { GenericNoteDetail, HandlerInfo } from '../types/api'
import { useNoteAction } from './useNoteAction'

/** {@link useCardDeepLinks} 的參數。Options of {@link useCardDeepLinks}. */
interface CardDeepLinksOptions {
  /** 目前顯示的筆記 ID；null 時（卡片還沒讀好）提示稍後再按。The note on screen. */
  noteId: number | null
  /** 打開筆記欄位視窗並定位。Opens the fields dialog. */
  openFields: (focus: NoteFocus | null) => void
  /** 打開 AI 分析與話題。Opens the topics dialog. */
  openTopics: (noteId: number) => void
}

/** 等使用者回答的事。What is waiting for the user. */
type Pending =
  | { kind: 'confirm'; handlerName: string; noteId: number; request: PlannedAction & { confirm: ActionConfirm } }
  | { kind: 'choose-field'; title: string; fields: { name: string; title: string }[]; note: GenericNoteDetail }
  | { kind: 'add-audio'; handler: HandlerInfo; note: GenericNoteDetail; initialTarget: string }
  | { kind: 'tts-audio'; handlerName: string; noteId: number; field: string; index: string }
  | { kind: 'audio-menu'; handler: HandlerInfo; note: GenericNoteDetail; menu: AudioMenu }

/** 攔下後網頁做不到時的提示標題。The toast title when the web cannot do it. */
const NO_EFFECT_TITLE = '這個按鈕在這裡沒有作用'

/**
 * 卡面深連結在網頁的處理（§7.3）：卡面 iframe 攔下名單內的連結後交給 `handle`，這裡讀最新的筆記與 handler、
 * 比對 Card_ID，再依 `planDeepLink` 呼叫 P2 的能力（編輯視窗定位、具名動作、加音檔、「⋯」選單、AI 話題）。
 * 攔下之後就不會再開 TG，所以每一種做不到的情況都要提示。回傳的 `element` 要畫在頁面上（確認視窗等）。
 * Handles the card faces' deep links on the web; every failure is reported, since the link no longer opens TG.
 * @returns `handle` 與要畫出的對話框。The handler and the dialogs to render.
 */
export function useCardDeepLinks({ noteId, openFields, openTopics }: CardDeepLinksOptions): {
  handle: (start: string) => void
  element: ReactNode
} {
  const queryClient = useQueryClient()
  const [pending, setPending] = useState<Pending | null>(null)
  const run = useNoteAction()
  // 讀取期間使用者可能換了卡片：讀完以目前顯示的那張為準
  const currentNote = useRef(noteId)
  useEffect(() => {
    currentNote.current = noteId
  }, [noteId])

  const handle = useCallback(
    (start: string) => {
      const link = parseDeepLink(start)
      if (!link) {
        toast.error('網頁看不懂這個按鈕', { description: start })
        return
      }
      if (noteId === null) {
        toast.error(NO_EFFECT_TITLE, { description: '卡片還沒讀好，請稍後再按一次。' })
        return
      }
      void (async () => {
        let note: GenericNoteDetail
        let handlers: HandlerInfo[]
        try {
          // 卡面可能已經過時：一律讀最新的筆記再判斷；handler 清單沿用快取
          ;[note, handlers] = await Promise.all([
            queryClient.fetchQuery({
              queryKey: ['note', noteId],
              queryFn: () => FluencyTidesAPI.getNote(noteId),
              staleTime: 0,
              retry: retryTransient,
            }),
            queryClient.ensureQueryData({ queryKey: ['handlers'], queryFn: FluencyTidesAPI.listHandlers, retry: retryTransient }),
          ])
        } catch (error) {
          if (!isBackendError(error)) console.error('[useCardDeepLinks] 讀卡片或 handler 失敗', { start, noteId }, error)
          toast.error('讀不到這張卡片或卡片類型的設定', { description: describeApiError(error).message })
          return
        }
        try {
          if (currentNote.current !== noteId) {
            toast.info('已經換到另一張卡片，剛才的按鈕沒有執行。')
            return
          }
          const handlerName = note.handler
          if (!handlerName) {
            toast.error(NO_EFFECT_TITLE, { description: `這種卡片（${note.note_type}）沒有負責的 handler，網頁不能處理它的按鈕。` })
            return
          }
          const handler = handlers.find((item) => item.name === handlerName)
          if (!handler) {
            toast.error(NO_EFFECT_TITLE, { description: `卡片類型的設定裡沒有 ${handlerName}，請重新整理頁面後再試。` })
            return
          }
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
                fields: plan.fields.map((name) => ({ name, title: handler.json_field_specs?.[name]?.title ?? name })),
              })
              break
            case 'run': {
              const { confirm } = plan.request
              if (confirm) setPending({ kind: 'confirm', handlerName, noteId, request: { ...plan.request, confirm } })
              else run.mutate({ handlerName, noteId, ...plan.request })
              break
            }
            case 'add-audio':
              setPending({ kind: 'add-audio', handler, note, initialTarget: plan.initialTarget })
              break
            case 'tts-audio':
              setPending({ kind: 'tts-audio', handlerName, noteId, field: plan.field, index: plan.index })
              break
            case 'audio-menu':
              setPending({ kind: 'audio-menu', handler, note, menu: plan.menu })
              break
            case 'topics':
              openTopics(noteId)
              break
            case 'error':
              toast.error(NO_EFFECT_TITLE, { description: plan.message })
              break
          }
        } catch (error) {
          // 網頁自己的錯（例如回應的形狀和前端的假設不同）：攔下後沒有別的地方會說
          console.error('[useCardDeepLinks] 處理卡面按鈕失敗', { start, noteId }, error)
          toast.error('網頁處理這個按鈕時出錯', { description: '請重新整理頁面後再試，或改用 TG。' })
        }
      })()
    },
    [noteId, openFields, openTopics, queryClient, run],
  )

  const close = () => setPending(null)
  let element: ReactNode = null
  if (pending?.kind === 'confirm') {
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
      openFields(sectionFocus(pending.note, name))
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
  } else if (pending?.kind === 'audio-menu') {
    const { handler, note, menu } = pending
    element = (
      <AudioMenuDialog
        menu={menu}
        onCancel={close}
        onUpload={() => menu.upload !== null && setPending({ kind: 'add-audio', handler, note, initialTarget: menu.upload })}
        onDelete={(clip) => setPending({ kind: 'confirm', handlerName: handler.name, noteId: note.note_id, request: clip.request })}
      />
    )
  } else if (pending?.kind === 'tts-audio') {
    element = (
      <TtsAudioDialog
        handlerName={pending.handlerName}
        noteId={pending.noteId}
        fieldName={pending.field}
        index={pending.index}
        onClose={close}
      />
    )
  }
  return { handle, element }
}
