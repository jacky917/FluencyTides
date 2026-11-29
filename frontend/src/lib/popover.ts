/**
 * 浮出說明框的位置計算（`components/shared/InfoPopover.tsx` 用）。
 * Positioning for floating explanation bubbles.
 */

/** 說明框離視窗左右邊緣至少留的空間（px）。The minimum gap to the viewport edges. */
export const POPOVER_MARGIN = 16

/**
 * 說明框相對於按鈕左緣的水平位移：預設和按鈕左緣對齊，超出視窗右邊時往左移，但不超出視窗左邊。
 * The bubble's horizontal offset from the button's left edge: aligned with it by default, shifted left
 * when it would leave the viewport on the right, never past the left edge.
 * @param anchorLeft - 按鈕左緣在視窗中的位置。The button's left edge in the viewport.
 * @param bubbleWidth - 說明框的寬度。The bubble's width.
 * @param viewportWidth - 視窗寬度。The viewport width.
 * @param margin - 離邊緣至少留的空間。The minimum gap to the edges.
 * @returns 位移（px，負數表示往左）。The offset, negative meaning to the left.
 */
export function popoverOffset(
  anchorLeft: number,
  bubbleWidth: number,
  viewportWidth: number,
  margin = POPOVER_MARGIN,
): number {
  const overflowRight = anchorLeft + bubbleWidth - (viewportWidth - margin)
  const shift = overflowRight > 0 ? -overflowRight : 0
  const minShift = margin - anchorLeft
  return Math.max(shift, Math.min(0, minShift))
}

/** 說明框在按鈕的上方或下方。Whether the bubble opens below or above the button. */
export type PopoverPlacement = 'below' | 'above'

/**
 * 說明框要開在按鈕下方還是上方：預設下方；下方放不下而上方放得下時改到上方，兩邊都放不下時維持下方。
 * Below by default; above when it does not fit below but fits above; below when neither fits.
 * @param anchorTop - 按鈕上緣在視窗中的位置。The button's top in the viewport.
 * @param anchorBottom - 按鈕下緣在視窗中的位置。The button's bottom in the viewport.
 * @param bubbleHeight - 說明框的高度（含間距）。The bubble's height, gap included.
 * @param viewportHeight - 視窗高度。The viewport height.
 * @param margin - 離邊緣至少留的空間。The minimum gap to the edges.
 * @returns 上方或下方。Above or below.
 */
export function popoverPlacement(
  anchorTop: number,
  anchorBottom: number,
  bubbleHeight: number,
  viewportHeight: number,
  margin = POPOVER_MARGIN,
): PopoverPlacement {
  const fitsBelow = anchorBottom + bubbleHeight <= viewportHeight - margin
  const fitsAbove = anchorTop - bubbleHeight >= margin
  return !fitsBelow && fitsAbove ? 'above' : 'below'
}
