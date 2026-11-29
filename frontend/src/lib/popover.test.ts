import { describe, expect, it } from 'vitest'
import { POPOVER_MARGIN, popoverOffset, popoverPlacement } from './popover'

describe('popoverOffset', () => {
  it('aligns with the button when the bubble fits', () => {
    expect(popoverOffset(100, 200, 1280)).toBe(0)
  })

  it('shifts left just enough to stay inside the right edge', () => {
    // 按鈕在 340、說明框 320 寬、視窗 375：右緣要停在 375 - 16 = 359
    expect(popoverOffset(340, 320, 375)).toBe(359 - (340 + 320))
  })

  it('never shifts past the left edge, even when the bubble is too wide', () => {
    expect(popoverOffset(40, 500, 375)).toBe(POPOVER_MARGIN - 40)
  })

  it('does not shift right when the button itself is close to the left edge', () => {
    expect(popoverOffset(8, 100, 375)).toBe(0)
  })
})

describe('popoverPlacement', () => {
  it('opens below when there is room', () => {
    expect(popoverPlacement(100, 120, 200, 800)).toBe('below')
  })

  it('opens above near the bottom of the screen when it fits there', () => {
    expect(popoverPlacement(700, 720, 200, 800)).toBe('above')
  })

  it('stays below when it fits neither way', () => {
    expect(popoverPlacement(100, 120, 900, 800)).toBe('below')
  })

  it('counts the margin at both edges', () => {
    expect(popoverPlacement(500, 520, 270, 800)).toBe('above') // 520 + 270 > 800 - 16
    expect(popoverPlacement(500, 520, 264, 800)).toBe('below') // 520 + 264 = 784 = 800 - 16
  })
})
