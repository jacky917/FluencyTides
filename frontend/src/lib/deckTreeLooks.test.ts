import { describe, expect, it } from 'vitest'
import {
  DECK_TREE_LOOKS,
  DEFAULT_DECK_TREE_LOOK,
  parentDeck,
  parseDeckTreeLook,
  parseDeckTreeLookSettings,
  tileLevelFor,
} from './deckTreeLooks'

describe('parseDeckTreeLook', () => {
  it('keeps a known look', () => {
    for (const { id } of DECK_TREE_LOOKS) expect(parseDeckTreeLook(id)).toBe(id)
  })

  it('falls back to the original look for anything else, removed looks included', () => {
    expect(DEFAULT_DECK_TREE_LOOK).toBe('plain')
    for (const raw of [null, undefined, '', 'GROUPS', 2, {}, 'outline', 'boxes']) expect(parseDeckTreeLook(raw)).toBe('plain')
  })
})

describe('parseDeckTreeLookSettings', () => {
  it('keeps a look per device', () => {
    expect(parseDeckTreeLookSettings({ mobile: 'tiles', desktop: 'lines' })).toEqual({ mobile: 'tiles', desktop: 'lines' })
  })

  it('applies an old single look to both devices', () => {
    expect(parseDeckTreeLookSettings('groups')).toEqual({ mobile: 'groups', desktop: 'groups' })
    expect(parseDeckTreeLookSettings('boxes')).toEqual({ mobile: 'plain', desktop: 'plain' })
  })

  it('fills in the default for missing or unknown values', () => {
    expect(parseDeckTreeLookSettings({ mobile: 'compact' })).toEqual({ mobile: 'compact', desktop: 'plain' })
    expect(parseDeckTreeLookSettings({ mobile: 'nope', desktop: 3 })).toEqual({ mobile: 'plain', desktop: 'plain' })
    for (const raw of [null, undefined, 2, [], Object.create({ mobile: 'tiles' })]) {
      expect(parseDeckTreeLookSettings(raw)).toEqual({ mobile: 'plain', desktop: 'plain' })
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
