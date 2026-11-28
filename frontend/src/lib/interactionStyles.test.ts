import { describe, expect, it } from 'vitest'
import { FIELD_ERROR, FIELD_FOCUS, TINT_PRESSED, TINT_PRESSED_OUTLINE } from './interactionStyles'
import { cn } from './utils'

/** `cn` 合併後的 class 清單。The classes left after merging. */
const merged = (...inputs: string[]) => cn(...inputs).split(/\s+/)

describe('interaction styles merged with cn', () => {
  it('turns a field in error red, also when focused', () => {
    const classes = merged('border border-input', FIELD_FOCUS, FIELD_ERROR)
    expect(classes).not.toContain('border-input')
    expect(classes).not.toContain('focus-visible:border-focus')
    expect(classes).not.toContain('focus-visible:ring-focus-ring')
    expect(classes).toContain('focus-visible:border-destructive')
    expect(classes).toContain('focus-visible:ring-danger-ring')
  })

  it('keeps the aria-invalid red styles next to a field’s own border', () => {
    const classes = merged('border border-input', FIELD_FOCUS)
    expect(classes).toContain('border-input')
    expect(classes).toContain('aria-invalid:border-destructive')
    expect(classes).toContain('aria-invalid:focus-visible:ring-danger-ring')
  })

  it('replaces the gray hover of ghost and outline buttons with the light blue tint', () => {
    const ghost = merged('hover:bg-accent hover:text-accent-foreground', TINT_PRESSED)
    expect(ghost).not.toContain('hover:bg-accent')
    expect(ghost).not.toContain('hover:text-accent-foreground')
    expect(ghost).toContain('aria-pressed:bg-tint')

    const outline = merged('border border-input hover:bg-accent', TINT_PRESSED_OUTLINE)
    expect(outline).not.toContain('hover:bg-accent')
    expect(outline).toContain('aria-pressed:border-tint-border')
  })
})
