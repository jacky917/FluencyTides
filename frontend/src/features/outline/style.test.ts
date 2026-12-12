import { describe, expect, it } from 'vitest'
import { DEFAULT_MOTION, defineStyle } from './style'

interface Sample {
  motion: { durationMs: number; easing: string }
  colors: { card: { fill: string; text: string }; badge: string }
  sizes: number[]
  gap: number
}

const base: Sample = {
  motion: { ...DEFAULT_MOTION },
  colors: { card: { fill: 'white', text: 'black' }, badge: 'blue' },
  sizes: [1, 2],
  gap: 6,
}

describe('defineStyle', () => {
  it('overrides only the given fields, level by level', () => {
    const style = defineStyle(base, { colors: { card: { fill: 'navy' } }, gap: 4 })
    expect(style).toEqual({
      motion: base.motion,
      colors: { card: { fill: 'navy', text: 'black' }, badge: 'blue' },
      sizes: [1, 2],
      gap: 4,
    })
  })

  it('replaces arrays whole and keeps the base for undefined fields', () => {
    expect(defineStyle(base, { sizes: [9], gap: undefined })).toMatchObject({ sizes: [9], gap: 6 })
  })

  it('leaves the base untouched and can be a base itself', () => {
    const middle = defineStyle(base, { motion: { durationMs: 0 } })
    const top = defineStyle(middle, { colors: { badge: 'red' } })
    expect(base.motion.durationMs).toBe(200)
    expect(top.motion).toEqual({ durationMs: 0, easing: 'ease-out' })
    expect(top.colors.badge).toBe('red')
    expect(Object.isFrozen(top)).toBe(true)
    expect(Object.isFrozen(top.motion)).toBe(true)
    expect(Object.isFrozen(top.sizes)).toBe(true)
  })

  it('does not freeze the objects it was given', () => {
    const sizes = [9]
    defineStyle(base, { sizes })
    expect(Object.isFrozen(sizes)).toBe(false)
    expect(Object.isFrozen(base.colors)).toBe(false)
  })
})
