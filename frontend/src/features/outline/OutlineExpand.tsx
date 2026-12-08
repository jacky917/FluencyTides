/**
 * 大綱共用的展開區塊（`docs/wip/outline_shared_component_FEAT_2026-12-08.md` D3）：子項目整塊用 CSS grid 的
 * `grid-template-rows: 0fr ↔ 1fr` 過渡高度並淡入淡出，不用量高度。
 *
 * - 收起著的內容不畫（深的樹不會一開始就畫幾百列）：收起時等動畫播完才拿掉，所以收起也看得到動畫。
 *   看不見的列不在頁面上，「找選取的列」（`aria-current`）也就不會找到收起著的列。
 * - 一開始就是展開的（例如回到頁面時照記下的狀態）直接畫出來，不播動畫。
 * - 收起的動畫進行中內容設成 `inert`：鍵盤與螢幕報讀不會進到正在消失的列。
 * - 只在收起與動畫進行中裁掉超出的部分，平常不裁（焦點框不會被切掉）。
 * - 系統設定減少動態效果時不動畫（{@link useMotionDuration}）。
 *
 * The shared expand region of the outline: animates its height with a grid row transition.
 */

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import type { OutlineMotion } from './style'
import { useMotionDuration } from './useReducedMotion'

/** 動畫結束後多等一點才取消裁切、拿掉內容（計時器與畫面更新不完全同步）。Extra wait after the motion. */
const MOTION_SLACK_MS = 50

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
  const duration = useMotionDuration(motion)
  // 展開著或收起動畫還沒播完時畫內容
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
    // 收起：動畫播完才拿掉內容；展開：動畫播完才不裁。用計時器而不是 transitionend：不動畫時沒有那個事件
    const settle = open ? () => setClipping(false) : () => setMounted(false)
    setClipping(true)
    if (duration <= 0) {
      settle()
      return
    }
    const timer = window.setTimeout(settle, duration + MOTION_SLACK_MS)
    return () => window.clearTimeout(timer)
  }, [open, duration])

  // 收起時（動畫進行中）內容不能聚焦（React 18 不認得 inert 屬性，直接設在元素上）
  useEffect(() => {
    if (outer.current) outer.current.inert = !open
  }, [open])

  return (
    <div
      ref={outer}
      style={{
        display: 'grid',
        // 欄寬上限是容器寬：grid 項目預設不會比內容的最小寬度窄，不這樣設，一行放不下的長名稱（`truncate`）
        // 會把整塊撐得比容器寬，列尾的數字和按鈕被擠到外面
        gridTemplateColumns: 'minmax(0, 1fr)',
        gridTemplateRows: open ? '1fr' : '0fr',
        opacity: open ? 1 : 0,
        transition:
          duration > 0
            ? `grid-template-rows ${duration}ms ${motion.easing}, opacity ${duration}ms ${motion.easing}`
            : undefined,
      }}
    >
      <div className={className} style={{ minHeight: 0, overflow: clipping || !open ? 'hidden' : undefined }}>
        {mounted && children}
      </div>
    </div>
  )
}
