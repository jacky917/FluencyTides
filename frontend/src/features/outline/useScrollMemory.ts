/**
 * 捲動位置的記憶（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D7）：掛上時回到記下的位置；捲動停下來時
 * 回報，卸載（例如跳到卡片頁）時再回報一次。存在哪裡由呼叫端決定。
 *
 * Restores the scroll position on mount and reports it when scrolling stops and on unmount.
 */

import { useEffect, useLayoutEffect, useRef } from 'react'

/** 捲動停下多久後回報位置（毫秒）。The scroll report delay. */
export const SCROLL_REPORT_MS = 150

/**
 * 捲動容器的記憶。Scroll memory for a scroll container.
 * @param initialScrollTop - 一開始的捲動位置（px）。The initial position.
 * @param onScrollChange - 捲動位置改變。Called with the position.
 * @returns 要掛在捲動容器上的 ref 與 onScroll。The ref and onScroll for the container.
 */
export function useScrollMemory<E extends HTMLElement = HTMLDivElement>(
  initialScrollTop: number,
  onScrollChange?: (scrollTop: number) => void,
) {
  const ref = useRef<E>(null)
  const lastScroll = useRef(initialScrollTop)
  const reportTimer = useRef<number | undefined>(undefined)
  const report = useRef(onScrollChange)
  useEffect(() => {
    report.current = onScrollChange
  })
  useLayoutEffect(() => {
    if (ref.current) ref.current.scrollTop = initialScrollTop
    // 只在掛上時恢復一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  useEffect(
    () => () => {
      window.clearTimeout(reportTimer.current)
      report.current?.(lastScroll.current)
    },
    [],
  )
  const onScroll = () => {
    lastScroll.current = ref.current?.scrollTop ?? 0
    window.clearTimeout(reportTimer.current)
    reportTimer.current = window.setTimeout(() => report.current?.(lastScroll.current), SCROLL_REPORT_MS)
  }
  return { ref, onScroll }
}
