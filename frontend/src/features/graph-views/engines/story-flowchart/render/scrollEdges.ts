/**
 * 捲動按鈕的目的地與位置（給 `ScrollControls` 與 StoryFlowchart 共用）。
 * Scroll edges and positions shared by the scroll controls and the flowchart.
 */

/** 捲動的目的地。Where a scroll button goes. */
export type ScrollEdge = 'top' | 'bottom'

/**
 * 捲動到某一端時的 `scrollTop`。The `scrollTop` for an edge.
 * @param edge - 目的地。The edge.
 * @param scrollHeight - 捲動區的內容高度；超過最大值時瀏覽器會自動夾住。The scroll height; browsers clamp it.
 * @returns 捲動位置。The scroll position.
 */
export function scrollTarget(edge: ScrollEdge, scrollHeight: number): number {
  return edge === 'top' ? 0 : Math.max(0, scrollHeight)
}

/** 捲動按鈕，由上而下。The scroll buttons, top first. */
export const BUTTONS: ReadonlyArray<{ id: ScrollEdge; label: string; glyph: string }> = [
  { id: 'top', label: '到最上面', glyph: '▲' },
  { id: 'bottom', label: '到最下面', glyph: '▼' },
]
