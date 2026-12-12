/**
 * 系統的「減少動態效果」設定（`docs/wip/outline_shared_component_FEAT_2026-12-08.md` G7）。大綱的過渡寫在
 * inline style（長度由樣式決定），Tailwind 的 `motion-reduce:` class 蓋不過 inline style，所以由這裡決定
 * 動畫長度；設定在使用中改變也會跟著更新。
 *
 * The system's reduced-motion setting. The outline's transitions are inline styles, which a `motion-reduce:`
 * class cannot override, so the duration is decided here; it follows changes while the page is open.
 */

import { useSyncExternalStore } from 'react'
import type { OutlineMotion } from './style'

const QUERY = '(prefers-reduced-motion: reduce)'

/** 這個環境的 media query（測試環境沒有 matchMedia）。The media query, or null without matchMedia. */
const mediaQuery = (): MediaQueryList | null =>
  typeof window !== 'undefined' && typeof window.matchMedia === 'function' ? window.matchMedia(QUERY) : null

const subscribe = (onChange: () => void) => {
  const query = mediaQuery()
  query?.addEventListener('change', onChange)
  return () => query?.removeEventListener('change', onChange)
}

const snapshot = () => mediaQuery()?.matches ?? false

/**
 * 實際的動畫長度：系統設定減少動態效果時為 0（不動畫）。The effective duration: 0 under reduced motion.
 * @param motion - 樣式的動畫。The style's motion.
 * @returns 毫秒。Milliseconds.
 */
export function useMotionDuration(motion: OutlineMotion): number {
  const reduced = useSyncExternalStore(subscribe, snapshot, () => false)
  return reduced ? 0 : Math.max(0, motion.durationMs)
}
