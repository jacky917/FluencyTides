import { describe, expect, it } from 'vitest'
import { readGraphDeck, readTreeView, treeCameraScope, withGraphDeck, withTreeView } from './graphParams'

describe('graph deck parameter', () => {
  it('tells an absent deck from all decks', () => {
    expect(readGraphDeck(new URLSearchParams(''))).toBeUndefined()
    expect(readGraphDeck(new URLSearchParams('deck='))).toBeNull()
    expect(readGraphDeck(new URLSearchParams('deck=A%3A%3AB'))).toBe('A::B')
  })

  it('round-trips and keeps other parameters', () => {
    const next = withGraphDeck(new URLSearchParams('view=list'), 'A::B')
    expect(readGraphDeck(next)).toBe('A::B')
    expect(next.get('view')).toBe('list')
    expect(readGraphDeck(withGraphDeck(next, null))).toBeNull()
  })
})

describe('tree view parameter', () => {
  it('reads known values only', () => {
    expect(readTreeView(new URLSearchParams('view=list'))).toBe('list')
    expect(readTreeView(new URLSearchParams('view=graph'))).toBe('graph')
    expect(readTreeView(new URLSearchParams('view=table'))).toBeNull()
    expect(readTreeView(new URLSearchParams(''))).toBeNull()
  })

  it('keeps the deck when switching', () => {
    const next = withTreeView(new URLSearchParams('deck=A'), 'graph')
    expect(next.toString()).toBe('deck=A&view=graph')
  })
})

describe('treeCameraScope', () => {
  it('separates depths and layouts', () => {
    const keys = new Set([
      treeCameraScope('s', 1, true),
      treeCameraScope('s', 2, true),
      treeCameraScope('s', 1, false),
      treeCameraScope('t', 1, true),
    ])
    expect(keys.size).toBe(4)
  })
})
