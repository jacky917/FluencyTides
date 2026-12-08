import { describe, expect, it } from 'vitest'
import {
  DECK_TREE_LOOKS,
  DEFAULT_DECK_TREE_LOOK,
  parentDeck,
  parseDeckTreeLook,
  resolveDeckTreeLook,
  tileLevelFor,
} from './deckTreeLooks'

describe('parseDeckTreeLook', () => {
  it('keeps a known look', () => {
    for (const { id } of DECK_TREE_LOOKS) expect(parseDeckTreeLook(id)).toBe(id)
  })

  it('falls back to following the outline style for anything else', () => {
    expect(DEFAULT_DECK_TREE_LOOK).toBe('outline')
    for (const raw of [null, undefined, '', 'GROUPS', 2, {}]) expect(parseDeckTreeLook(raw)).toBe('outline')
  })
})

describe('resolveDeckTreeLook', () => {
  it('follows the outline style by default', () => {
    expect(resolveDeckTreeLook('outline', false)).toBe('plain')
    expect(resolveDeckTreeLook('outline', true)).toBe('boxes')
  })

  it('uses a fixed look whatever the outline style', () => {
    for (const look of ['plain', 'boxes', 'groups', 'lines', 'tiles', 'compact'] as const) {
      expect(resolveDeckTreeLook(look, false)).toBe(look)
      expect(resolveDeckTreeLook(look, true)).toBe(look)
    }
  })
})

describe('parentDeck', () => {
  it('drops the last level', () => {
    expect(parentDeck('口說三語::日常會話::點餐')).toBe('口說三語::日常會話')
    expect(parentDeck('口說三語')).toBeNull()
    expect(parentDeck(null)).toBeNull()
  })
})

describe('tileLevelFor', () => {
  it('stays when the level itself or one of its decks is selected', () => {
    expect(tileLevelFor('口說三語', '口說三語')).toBe('口說三語')
    expect(tileLevelFor('口說三語', '口說三語::日常會話')).toBe('口說三語')
    expect(tileLevelFor(null, 'TOEIC')).toBeNull()
    expect(tileLevelFor(null, null)).toBeNull()
  })

  it('moves to the level holding a deck selected elsewhere', () => {
    expect(tileLevelFor(null, '口說三語::日常會話')).toBe('口說三語')
    expect(tileLevelFor('TOEIC', '口說三語::日常會話::點餐')).toBe('口說三語::日常會話')
    // 選了「全部牌組」回到最上層
    expect(tileLevelFor('口說三語', null)).toBeNull()
  })
})
