import { describe, expect, it } from 'vitest'
import {
  DEFAULT_OUTLINE_STYLE_SETTINGS,
  outlineDevice,
  pickOutlineStyle,
  sanitizeOutlineStyleSettings,
} from './outlineStyles'

describe('sanitizeOutlineStyleSettings', () => {
  it('fills missing, broken and unknown values with the defaults', () => {
    for (const raw of [null, undefined, 'x', 3, [], {}]) {
      expect(sanitizeOutlineStyleSettings(raw)).toEqual(DEFAULT_OUTLINE_STYLE_SETTINGS)
    }
    expect(
      sanitizeOutlineStyleSettings({ graph: { mobile: 'cards', desktop: 'fancy' }, cards: 'cards', extra: 1 }),
    ).toEqual({ graph: { mobile: 'cards', desktop: 'default' }, cards: { mobile: 'default', desktop: 'default' } })
  })

  it('ignores inherited keys', () => {
    const raw = Object.create({ graph: { mobile: 'cards', desktop: 'cards' } })
    expect(sanitizeOutlineStyleSettings(raw)).toEqual(DEFAULT_OUTLINE_STYLE_SETTINGS)
  })
})

describe('pickOutlineStyle', () => {
  const settings = sanitizeOutlineStyleSettings({ cards: { mobile: 'cards', desktop: 'default' } })

  it('uses the mobile style only when stacked', () => {
    expect(outlineDevice('stacked')).toBe('mobile')
    for (const mode of ['full', 'partial', null] as const) expect(outlineDevice(mode)).toBe('desktop')
    expect(pickOutlineStyle(settings, 'cards', 'stacked')).toBe('cards')
    expect(pickOutlineStyle(settings, 'cards', 'partial')).toBe('default')
    expect(pickOutlineStyle(settings, 'graph', 'stacked')).toBe('default')
  })
})
