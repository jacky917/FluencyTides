import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { FluencyTidesAPI } from '../api/client'
import { describeApiError, failureTitle, isBackendError } from '../lib/apiError'
import type { GenericNoteDetail, NoteActionResponse } from '../types/api'

/** 一次具名動作。One named action. */
export interface NoteActionRequest {
  handlerName: string
  noteId: number
  action: string
  params: Record<string, unknown>
  /** 給使用者看的動作名稱（例如「刪除」），成功與失敗的提示用。What the action is called. */
  label: string
  /** 成功時的提示；省略時是「已{label}」。The success message. */
  success?: string
}

/**
 * 動作之後要重新整理的查詢：卡面、卡片清單、圖譜，以及知識圖譜頁另外存的筆記（`['note', 'handler', …]`；
 * 筆記本身的 `['note', noteId]` 直接換成回應）。不重新讀圖譜頁那份的話，在那裡打開的編輯視窗會一直顯示舊的內容。
 * Queries refreshed afterwards.
 */
const REFRESH_KEYS = [['card-view'], ['cards'], ['graph'], ['note', 'handler']]

/**
 * 執行具名動作（`POST /handlers/{name}/notes/{id}/actions/{action}`）：成功時把回應的筆記放進
 * `['note', noteId]` 的快取（編輯視窗直接換成新的內容，不必再讀一次），重新整理卡面與清單，提示同步失敗。
 * 失敗時顯示後端的原因；那一筆已經變了（409）或結果未知（5xx、沒有回應）時重新讀筆記。
 * Runs a named action and puts the returned note into the cache.
 * @param onDone - 成功後（例如關掉選單）。Called after success.
 * @returns react-query 的 mutation。The mutation.
 */
export function useNoteAction(onDone?: (note: GenericNoteDetail, request: NoteActionRequest) => void) {
  const queryClient = useQueryClient()
  return useMutation<NoteActionResponse, unknown, NoteActionRequest>({
    mutationFn: ({ handlerName, noteId, action, params }) =>
      FluencyTidesAPI.runNoteAction(handlerName, noteId, action, params),
    onSuccess: (result, request) => {
      // react-query 把 onSuccess 和寫入放在同一個 try 裡：這裡拋錯會再跑 onError，已成功的動作被報成失敗。
      // 動作已經寫入，網頁自己的錯只記下來
      try {
        const { sync_warning: syncWarning, ...note } = result
        queryClient.setQueryData(['note', request.noteId], note)
        toast.success(request.success ?? `已${request.label}`)
        if (syncWarning) toast.warning('同步 AnkiWeb 失敗', { description: syncWarning })
        onDone?.(note, request)
      } catch (error) {
        console.error(`[useNoteAction] ${request.action} 已完成，之後更新畫面時出錯`, error)
        queryClient.invalidateQueries({ queryKey: ['note', request.noteId] })
      }
    },
    onError: (err, request) => {
      const info = describeApiError(err)
      if (!isBackendError(err) && info.status !== 422) console.error(`[useNoteAction] ${request.action} 失敗`, err)
      // 那一筆變了（409），或結果未知（5xx、沒有回應，可能其實寫入了）：重新讀筆記，免得照著舊內容再按一次。
      // 後端說了失敗類型而且確定沒寫入時（連不上、設定有誤…）也照樣重讀：多讀一次無害
      const unknown = info.status === undefined || info.status >= 500
      if (info.status === 409 || unknown) queryClient.invalidateQueries({ queryKey: ['note', request.noteId] })
      toast.error(failureTitle(info.status, request.label, info.kind), {
        description: info.status === 409 ? `${info.message}（已重新讀取這張卡片）` : info.message,
      })
    },
    onSettled: () => REFRESH_KEYS.forEach((queryKey) => queryClient.invalidateQueries({ queryKey })),
  })
}
