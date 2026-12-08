/**
 * 大綱的共用基底（`docs/wip/outline_shared_component_FEAT_2026-12-08.md`）：樹狀結構、巢狀畫法、展開動畫、捲動記憶
 * 與樣式合併。主題大綱、牌組樹、卡片清單都在它上面加自己的資料、列與點擊規則。和圖檢視模組一樣不依賴網站
 * （ESLint 強制）：資料由 props 傳入、互動以 callback 回報。
 *
 * The shared outline base used by the topic outline, the deck tree and the card list. It does not depend on
 * the site.
 */

export { OutlineExpand } from './OutlineExpand'
export type { OutlineExpandProps } from './OutlineExpand'
export { OutlineChevron, OutlineTree } from './OutlineTree'
export type { OutlineChevronProps, OutlineItemState, OutlineTreeProps } from './OutlineTree'
export { DEFAULT_MOTION, defineStyle } from './style'
export type { OutlineMotion, StyleOverride } from './style'
export { expandableIds, visibleRows } from './tree'
export type { OutlineItem, OutlineRow } from './tree'
export { useMotionDuration } from './useReducedMotion'
export { SCROLL_REPORT_MS, useScrollMemory } from './useScrollMemory'
