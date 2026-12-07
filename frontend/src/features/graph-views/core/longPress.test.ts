import { describe, expect, it, vi } from 'vitest'
import { createLongPress, LONG_PRESS_DELAY } from './longPress'

/** 手動的計時器：`run()` 讓排著的計時器到期。A manual timer. */
function manualTimers() {
  let pending: (() => void) | null = null
  return {
    setTimer: (callback: () => void) => {
      pending = callback
      return 1
    },
    clearTimer: () => {
      pending = null
    },
    run: () => {
      const callback = pending
      pending = null
      callback?.()
    },
    get pending() {
      return pending !== null
    },
  }
}

const press = (clientX = 10, clientY = 10, button = 0) => ({ clientX, clientY, button })

describe('createLongPress', () => {
  it('fires after holding still and swallows the next click once', () => {
    const timers = manualTimers()
    const onLongPress = vi.fn()
    const lp = createLongPress({ onLongPress, ...timers })
    lp.pointerDown(press(5, 6))
    timers.run()
    expect(onLongPress).toHaveBeenCalledWith({ clientX: 5, clientY: 6 })
    lp.pointerEnd()
    expect(lp.consumeClick()).toBe(true)
    expect(lp.consumeClick()).toBe(false)
  })

  it('does not fire when released early, and the click goes through', () => {
    const timers = manualTimers()
    const onLongPress = vi.fn()
    const lp = createLongPress({ onLongPress, ...timers })
    lp.pointerDown(press())
    lp.pointerEnd()
    expect(timers.pending).toBe(false)
    expect(onLongPress).not.toHaveBeenCalled()
    expect(lp.consumeClick()).toBe(false)
  })

  it('cancels when the pointer moves beyond the tolerance (scrolling)', () => {
    const timers = manualTimers()
    const onLongPress = vi.fn()
    const lp = createLongPress({ onLongPress, tolerance: 10, ...timers })
    lp.pointerDown(press(0, 0))
    lp.pointerMove(press(3, 4))
    expect(timers.pending).toBe(true)
    lp.pointerMove(press(0, 11))
    expect(timers.pending).toBe(false)
    timers.run()
    expect(onLongPress).not.toHaveBeenCalled()
  })

  it('ignores buttons other than the primary one (side buttons stay with the browser)', () => {
    const timers = manualTimers()
    const onLongPress = vi.fn()
    const lp = createLongPress({ onLongPress, ...timers })
    for (const button of [1, 2, 3, 4]) lp.pointerDown(press(0, 0, button))
    expect(timers.pending).toBe(false)
  })

  it('treats contextmenu as a long press, once per press', () => {
    const timers = manualTimers()
    const onLongPress = vi.fn()
    const lp = createLongPress({ onLongPress, ...timers })
    // Android：計時器先到，接著來 contextmenu，不重複觸發
    lp.pointerDown(press())
    timers.run()
    lp.contextMenu({ clientX: 10, clientY: 10 })
    expect(onLongPress).toHaveBeenCalledTimes(1)
    // 滑鼠右鍵：沒有主要按鍵的按下，contextmenu 直接觸發
    lp.pointerDown(press())
    lp.pointerEnd()
    lp.contextMenu({ clientX: 1, clientY: 2 })
    expect(onLongPress).toHaveBeenLastCalledWith({ clientX: 1, clientY: 2 })
    expect(onLongPress).toHaveBeenCalledTimes(2)
  })

  it('opens again on every right click after a long press (each press starts fresh)', () => {
    const timers = manualTimers()
    const onLongPress = vi.fn()
    const lp = createLongPress({ onLongPress, ...timers })
    lp.pointerDown(press())
    timers.run()
    lp.pointerEnd()
    // 滑鼠右鍵：按下的是右鍵（不計時），接著的 contextmenu 照樣觸發，連按兩次都一樣
    for (const point of [{ clientX: 1, clientY: 1 }, { clientX: 2, clientY: 2 }]) {
      lp.pointerDown(press(point.clientX, point.clientY, 2))
      expect(timers.pending).toBe(false)
      lp.contextMenu(point)
      lp.pointerEnd()
    }
    expect(onLongPress).toHaveBeenCalledTimes(3)
    expect(onLongPress).toHaveBeenLastCalledWith({ clientX: 2, clientY: 2 })
  })

  it('does not swallow a later click after a right click', () => {
    const timers = manualTimers()
    const lp = createLongPress({ onLongPress: vi.fn(), ...timers })
    lp.contextMenu({ clientX: 0, clientY: 0 })
    lp.pointerDown(press())
    lp.pointerEnd()
    expect(lp.consumeClick()).toBe(false)
  })

  it('uses the default delay with real timers', () => {
    vi.useFakeTimers()
    try {
      const onLongPress = vi.fn()
      const lp = createLongPress({ onLongPress })
      lp.pointerDown(press())
      vi.advanceTimersByTime(LONG_PRESS_DELAY - 1)
      expect(onLongPress).not.toHaveBeenCalled()
      vi.advanceTimersByTime(1)
      expect(onLongPress).toHaveBeenCalledTimes(1)
      lp.dispose()
    } finally {
      vi.useRealTimers()
    }
  })
})
