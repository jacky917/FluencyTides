/**
 * 從圖譜跳到卡片頁（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D5）：圖譜的節點只有 note id，卡片頁要
 * card id 才會直接顯示那張卡，所以先查這張筆記的卡片、挑模板序號最小的一張（和 Anki 瀏覽器相同）。
 * 查詢和卡片頁「打開其他筆記」共用同一個 query key，按下時先預先查，放開時多半已經有結果。
 *
 * Jumping from the graph to the card page: look up the note's cards first, sharing the card page's query key.
 */

import type { QueryClient } from '@tanstack/react-query'
import { FluencyTidesAPI } from '../api/client'
import type { CardPage } from '../types/api'
import { BROWSE_PAGE_SIZE, pickNoteCard } from './cardBrowse'
import { retryTransient } from './apiError'
import { cardPageUrl } from './storyParams'

/** 查到的卡片多久內算新的、不重查（毫秒）。How long the lookup stays fresh. */
const LOOKUP_STALE_MS = 60_000

/**
 * 查一張筆記的卡片的 query 設定（和 `useCardNavigation` 的 key 相同）。
 * The query options of a note's cards.
 * @param noteId - 筆記 ID。The note.
 * @returns query 設定。The query options.
 */
export function noteCardsQuery(noteId: number) {
  return {
    queryKey: ['note-cards', String(noteId)] as const,
    queryFn: (): Promise<CardPage> => FluencyTidesAPI.browseCards({ q: `nid:${noteId}`, pageSize: BROWSE_PAGE_SIZE }),
    staleTime: LOOKUP_STALE_MS,
    retry: retryTransient,
  }
}

/**
 * 卡片頁的網址；這張筆記沒有卡片時為 null。The card page URL, or null when the note has no cards.
 * @param page - 查到的卡片。The looked-up cards.
 * @param noteId - 筆記 ID。The note.
 * @returns 網址，或 null。The URL, or null.
 */
export function noteCardUrl(page: Pick<CardPage, 'cards'>, noteId: number): string | null {
  const cardId = pickNoteCard(page.cards, [noteId])
  return cardId === null ? null : cardPageUrl([noteId], cardId)
}

/**
 * 預先查卡片（按下時）；失敗不提示，放開時再查一次。Prefetches the lookup.
 * @param queryClient - React Query。The query client.
 * @param noteId - 筆記 ID。The note.
 */
export function prefetchNoteCards(queryClient: QueryClient, noteId: number): void {
  void queryClient.prefetchQuery(noteCardsQuery(noteId))
}

/**
 * 查出卡片頁的網址。Looks up the card page URL.
 * @param queryClient - React Query。The query client.
 * @param noteId - 筆記 ID。The note.
 * @returns 網址；筆記沒有卡片（可能已被刪除）時為 null。查詢失敗時丟出錯誤。The URL, or null.
 */
export async function findNoteCardUrl(queryClient: QueryClient, noteId: number): Promise<string | null> {
  return noteCardUrl(await queryClient.fetchQuery(noteCardsQuery(noteId)), noteId)
}
