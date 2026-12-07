import { describe, expect, it } from 'vitest'
import type { CardSummary } from '../types/api'
import { noteCardUrl } from './cardJump'

const card = (card_id: number, note_id: number, ord: number): CardSummary => ({
  card_id,
  note_id,
  ord,
  deck_name: 'D',
  model_name: 'M',
  fields: {},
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
