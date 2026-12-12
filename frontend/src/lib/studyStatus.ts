/**
 * 卡片學習狀態的文字與顏色（`docs/wip/outline_shared_component_FEAT_2026-12-08.md` D8）。顏色和知識圖譜節點的
 * 預設狀態色相同（`features/graph-views/core/theme.ts` 的 `status-*`），同一個狀態在網站上看起來一樣。
 *
 * The labels and colours of a card's study status, matching the graph's default status colours.
 */

import type { StudyStatus } from '../types/api'

/** 狀態的文字。The label of each status. */
export const STUDY_STATUS_LABEL: Readonly<Record<StudyStatus, string>> = Object.freeze({
  new: '新卡',
  learning: '學習中',
  review: '複習',
  suspended: '暫停',
})

/** 狀態色點的 class（Tailwind 色票＝圖譜的預設狀態色）。The dot colour of each status. */
export const STUDY_STATUS_DOT: Readonly<Record<StudyStatus, string>> = Object.freeze({
  new: 'bg-sky-500',
  learning: 'bg-orange-600',
  review: 'bg-lime-500',
  suspended: 'bg-yellow-500',
})

/**
 * 是不是認得的學習狀態（樹狀圖譜節點的 `status` 是字串）。Whether a value is a known study status.
 * @param value - 要檢查的值。The value.
 * @returns 認得時為 true。True for a known status.
 */
export function isStudyStatus(value: unknown): value is StudyStatus {
  return typeof value === 'string' && Object.prototype.hasOwnProperty.call(STUDY_STATUS_LABEL, value)
}
