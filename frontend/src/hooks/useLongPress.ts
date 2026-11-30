import { useCallback, useEffect, useRef, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent } from 'react'

/** 按住多久算長按（毫秒）。How long a press must be held. */
export const LONG_PRESS_MS = 500

/** 手指移動超過這個距離（像素）就當成捲動，不算長按。Movement that cancels a long press. */
const MOVE_TOLERANCE = 8

/**
 * 長按（觸控與滑鼠都用 Pointer Events）：按住 {@link LONG_PRESS_MS} 不動就呼叫 `onLongPress`；移動、放開、離開時取消。
 * 長按觸發後的那次點擊與右鍵選單（手機長按會跳出）會被擋下。
 * A long press for touch and mouse, built on Pointer Events.
 * @param onLongPress - 長按時呼叫；省略時不做事（回傳的處理器照樣能掛上）。Called on a long press.
 * @returns 要掛在元素上的事件處理器。The handlers to spread on the element.
 */
export function useLongPress(onLongPress: (() => void) | undefined) {
  const timer = useRef<number | null>(null)
  const start = useRef<{ x: number; y: number } | null>(null)
  const fired = useRef(false)
  const callback = useRef(onLongPress)
  useEffect(() => {
    callback.current = onLongPress
  }, [onLongPress])

  const cancel = useCallback(() => {
    if (timer.current !== null) window.clearTimeout(timer.current)
    timer.current = null
    start.current = null
  }, [])
  useEffect(() => cancel, [cancel])

  return {
    onPointerDown: (event: ReactPointerEvent) => {
      // 只看主要按鍵；滑鼠右鍵、中鍵不算
      if (!callback.current || (event.pointerType === 'mouse' && event.button !== 0)) return
      fired.current = false
      start.current = { x: event.clientX, y: event.clientY }
      if (timer.current !== null) window.clearTimeout(timer.current)
      timer.current = window.setTimeout(() => {
        timer.current = null
        fired.current = true
        callback.current?.()
      }, LONG_PRESS_MS)
    },
    onPointerMove: (event: ReactPointerEvent) => {
      const origin = start.current
      if (origin && Math.hypot(event.clientX - origin.x, event.clientY - origin.y) > MOVE_TOLERANCE) cancel()
    },
    onPointerUp: cancel,
    onPointerLeave: cancel,
    onPointerCancel: cancel,
    onClickCapture: (event: ReactMouseEvent) => {
      if (fired.current) {
        fired.current = false
        event.preventDefault()
        event.stopPropagation()
      }
    },
    onContextMenu: (event: ReactMouseEvent) => {
      if (timer.current !== null || fired.current) event.preventDefault()
    },
  }
}
