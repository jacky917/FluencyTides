import { describe, expect, it } from 'vitest'
import { parseThemeChoice, resolveTheme } from './theme'

describe('parseThemeChoice', () => {
  it('keeps an explicit light or dark choice', () => {
    expect(parseThemeChoice('light')).toBe('light')
    expect(parseThemeChoice('dark')).toBe('dark')
  })

  it('treats a missing, unknown or malformed value as following the system', () => {
    expect(parseThemeChoice(null)).toBe('system')
    expect(parseThemeChoice(undefined)).toBe('system')
    expect(parseThemeChoice('system')).toBe('system')
    expect(parseThemeChoice('sepia')).toBe('system')
    expect(parseThemeChoice(1)).toBe('system')
  })
})

describe('resolveTheme', () => {
  it('uses the explicit choice whatever the system says', () => {
    expect(resolveTheme('light', true)).toBe('light')
    expect(resolveTheme('dark', false)).toBe('dark')
  })

  it('follows the system when nothing was chosen', () => {
    expect(resolveTheme('system', true)).toBe('dark')
    expect(resolveTheme('system', false)).toBe('light')
  })
})
