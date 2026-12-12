/**
 * 長按（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D4）：按住不動一段時間，或滑鼠右鍵、Android 長按的
 * `contextmenu`，都當成「長按」。主要按鍵（觸控）按住時觸發的長按，放開的那一次 click 要吃掉，不能再當成點一下；
 * 滑鼠右鍵本來就不會有 click，不吃。
 *
 * 與 React 無關（計時器由呼叫端給），方便測試；React 元件用 {@link useLongPress}。
 *
 * Long press: holding still, a right click or Android's long-press `contextmenu` all count; the click after a long
 * press is swallowed. React-free; components use `useLongPress`.
 */

/** 長按觸發的位置（視窗座標）。Where the long press happened, in client coordinates. */
export interface PressPoint {
  clientX: number
  clientY: number
}

/** 指標事件裡用得到的欄位。The pointer event fields used. */
export interface PressEvent extends PressPoint {
  button: number
}

/** {@link createLongPress} 的設定。Options of {@link createLongPress}. */
export interface LongPressOptions {
  /**
   * 長按觸發；回傳 false 表示這個位置沒有東西可長按（例如分類牌組），放開時的 click 照常。
   * Called on a long press; returning false means nothing was there, so the following click is kept.
   */
  onLongPress: (point: PressPoint) => boolean | void
  /** 按住多久算長按（毫秒）。The hold time in ms. */
  delay?: number
  /** 移動超過這個距離（px）就不算長按（在捲動或拖曳）。The move tolerance in px. */
  tolerance?: number
  /** 計時器（測試時可換掉）。Timer functions, replaceable in tests. */
  setTimer?: (callback: () => void, ms: number) => unknown
  clearTimer?: (handle: unknown) => void
}

/** 長按的預設時間（毫秒）。The default hold time. */
export const LONG_PRESS_DELAY = 500
/** 預設的移動容忍距離（px）。The default move tolerance. */
export const LONG_PRESS_TOLERANCE = 10

/** {@link createLongPress} 的回傳值。The long press controller. */
export interface LongPressController {
  pointerDown: (event: PressEvent) => void
  pointerMove: (event: PressEvent) => void
  /** 放開、取消或離開。Pointer up, cancel or leave. */
  pointerEnd: () => void
  /**
   * `contextmenu`（滑鼠右鍵、Android 長按）：同一次按下已經觸發過長按時忽略，否則立刻觸發（並取消還在計時的
   * 長按）。呼叫端要 `preventDefault`。
   * Handles `contextmenu`: ignored if this press already fired, otherwise fires at once. The caller prevents the
   * default.
   */
  contextMenu: (point: PressPoint) => void
  /**
   * 接下來的 click 要不要吃掉（主要按鍵按住時剛長按過）；問過一次就清掉。鍵盤觸發的 click 前面沒有按下，
   * 呼叫端不要拿它來問。
   * Whether to swallow this click; asking clears it. Do not ask for keyboard clicks.
   */
  consumeClick: () => boolean
  /** 清掉計時器（元件卸載時）。Clears the timer. */
  dispose: () => void
}

/**
 * 建立長按控制器。只看主要按鍵（`button === 0`）：右鍵走 `contextmenu`，滑鼠側鍵（上一頁、下一頁）完全不碰，
 * 交給瀏覽器。
 * Creates a long press controller; only the primary button is tracked, so side buttons stay with the browser.
 * @param options - 設定。The options.
 * @returns 控制器。The controller.
 */
export function createLongPress(options: LongPressOptions): LongPressController {
  const delay = options.delay ?? LONG_PRESS_DELAY
  const tolerance = options.tolerance ?? LONG_PRESS_TOLERANCE
  const setTimer = options.setTimer ?? ((callback: () => void, ms: number) => globalThis.setTimeout(callback, ms))
  const clearTimer = options.clearTimer ?? ((handle: unknown) => globalThis.clearTimeout(handle as ReturnType<typeof setTimeout>))
  let timer: unknown = null
  let start: PressPoint | null = null
  // 這一次按下已經觸發過長按（之後的 contextmenu 不再觸發）
  let fired = false
  let swallowClick = false
  // 主要按鍵按著（觸控按住）；只有這時觸發的長按，放開後才會有要吃掉的 click
  let primaryDown = false

  const cancel = () => {
    if (timer !== null) clearTimer(timer)
    timer = null
  }
  const fire = (point: PressPoint) => {
    cancel()
    fired = true
    const handled = options.onLongPress(point) !== false
    swallowClick = handled && primaryDown
  }

  return {
    pointerDown(event) {
      // 任何按鍵按下都是新的一次（上一次長按的去重到此為止），但只有主要按鍵會開始計時
      cancel()
      fired = false
      primaryDown = event.button === 0
      if (!primaryDown) return
      swallowClick = false
      start = { clientX: event.clientX, clientY: event.clientY }
      const point = start
      timer = setTimer(() => fire(point), delay)
    },
    pointerMove(event) {
      if (timer === null || !start) return
      if (Math.hypot(event.clientX - start.clientX, event.clientY - start.clientY) > tolerance) cancel()
    },
    pointerEnd() {
      cancel()
      primaryDown = false
    },
    contextMenu(point) {
      if (fired) return
      fire(point)
    },
    consumeClick() {
      const swallow = swallowClick
      swallowClick = false
      return swallow
    },
    dispose() {
      cancel()
    },
  }
}
