import { QueryClient } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { FluencyTidesAPI } from '../api/client'
import type { CardSummary } from '../types/api'
import { findNoteCardUrl, noteCardUrl, prefetchNoteCards } from './cardJump'

const card = (card_id: number, note_id: number, ord: number): CardSummary => ({
  card_id,
  note_id,
  ord,
  deck_name: 'D',
  model_name: 'M',
  fields: {},
  status: 'new',
})

describe('noteCardUrl', () => {
  it('points at the lowest template ordinal of the note', () => {
    expect(noteCardUrl({ cards: [card(12, 7, 1), card(11, 7, 0)] }, 7)).toBe('/cards?q=nid%3A7&card=11')
  })

  it('is null when the note has no cards', () => {
    expect(noteCardUrl({ cards: [card(5, 8, 0)] }, 7)).toBeNull()
    expect(noteCardUrl({ cards: [] }, 7)).toBeNull()
  })
})

describe('findNoteCardUrl', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('reuses the lookup started when the card was pressed', async () => {
    const browse = vi
      .spyOn(FluencyTidesAPI, 'browseCards')
      .mockResolvedValue({ cards: [card(11, 7, 0)], total: 1, page: 1, page_size: 50 })
    const queryClient = new QueryClient()
    prefetchNoteCards(queryClient, 7)
    await expect(findNoteCardUrl(queryClient, 7)).resolves.toBe('/cards?q=nid%3A7&card=11')
    expect(browse).toHaveBeenCalledTimes(1)
  })

  it('throws when the lookup fails, so the page can tell it from a missing card', async () => {
    // 後端說再試也沒用：不重試，錯誤直接回來
    vi.spyOn(FluencyTidesAPI, 'browseCards').mockRejectedValue({
      error_code: 'ANKI_UNREACHABLE',
      message: '連不上 Anki',
      retryable: false,
    })
    const queryClient = new QueryClient()
    prefetchNoteCards(queryClient, 7)
    await expect(findNoteCardUrl(queryClient, 7)).rejects.toMatchObject({ error_code: 'ANKI_UNREACHABLE' })
  })
})
