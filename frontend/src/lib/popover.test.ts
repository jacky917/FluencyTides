import { describe, expect, it } from 'vitest'
import { POPOVER_MARGIN, popoverOffset } from './popover'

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
