/**
 * 大綱共用的展開區塊（`docs/wip/outline_shared_component_FEAT_2026-12-08.md` D3）：子項目整塊用 CSS grid 的
 * `grid-template-rows: 0fr ↔ 1fr` 過渡高度並淡入淡出，不用量高度。
 *
 * - 沒展開過的內容不畫（深的樹不會一開始就畫幾百列）；展開過的收起後留著，收起才有動畫。
 * - 一開始就是展開的（例如回到頁面時照記下的狀態）直接畫出來，不播動畫。
 * - 收起時內容設成 `inert`：鍵盤與螢幕報讀不會進到看不見的列。
 * - 只在收起與動畫進行中裁掉超出的部分，平常不裁（焦點框不會被切掉）。
 * - 系統設定減少動態效果時不動畫（`motion-reduce`）。
 *
 * The shared expand region of the outline: animates its height with a grid row transition.
 */

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import type { OutlineMotion } from './style'

/** 動畫結束後多等一點才取消裁切（計時器與畫面更新不完全同步）。Extra wait before unclipping. */
const CLIP_RELEASE_SLACK_MS = 50

/** 系統是否設定減少動態效果。Whether the system asks for reduced motion. */
function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
}

/** {@link OutlineExpand} 的 props。Props of {@link OutlineExpand}. */
export interface OutlineExpandProps {
  /** 是否展開。Whether it is open. */
  open: boolean
  /** 動畫。The motion. */
  motion: OutlineMotion
  /** 內容。The content. */
  children: ReactNode
  /** 包住內容那一層的 class。The class of the element wrapping the content. */
  className?: string
}

/**
 * 展開區塊。An animated expand region.
 * @param props - 見 {@link OutlineExpandProps}。See {@link OutlineExpandProps}.
 * @returns 區塊 JSX。The region JSX.
 */
export function OutlineExpand({ open, motion, children, className }: OutlineExpandProps) {
  // 展開過才畫內容；之後一直留著，收起才看得到動畫
  const [mounted, setMounted] = useState(open)
  // 動畫進行中（或收起著）時裁掉超出的部分
  const [clipping, setClipping] = useState(!open)
  const outer = useRef<HTMLDivElement>(null)
  const first = useRef(true)

  if (open && !mounted) setMounted(true)

  useLayoutEffect(() => {
    // 一開始的狀態不算變化，不播動畫
    if (first.current) {
      first.current = false
      return
    }
    if (!open) {
      setClipping(true)
      return
    }
    // 展開：動畫播完才不裁。用計時器而不是 transitionend：減少動態效果時沒有過渡，不會有那個事件
    const duration = prefersReducedMotion() ? 0 : motion.durationMs
    if (duration <= 0) {
      setClipping(false)
      return
    }
    setClipping(true)
    const timer = window.setTimeout(() => setClipping(false), duration + CLIP_RELEASE_SLACK_MS)
    return () => window.clearTimeout(timer)
  }, [open, motion.durationMs])

  // 收起時內容不能聚焦（React 18 不認得 inert 屬性，直接設在元素上）
  useEffect(() => {
    if (outer.current) outer.current.inert = !open
  }, [open])

  return (
    <div
      ref={outer}
      className="motion-reduce:transition-none"
      style={{
        display: 'grid',
        gridTemplateRows: open ? '1fr' : '0fr',
        opacity: open ? 1 : 0,
        transition:
          motion.durationMs > 0
            ? `grid-template-rows ${motion.durationMs}ms ${motion.easing}, opacity ${motion.durationMs}ms ${motion.easing}`
            : undefined,
      }}
    >
      <div className={className} style={{ minHeight: 0, overflow: clipping || !open ? 'hidden' : undefined }}>
        {mounted && children}
      </div>
    </div>
  )
}
