/**
 * {@link createLongPress} 的 React 版：回傳的控制器在元件的生命週期內不變，卸載時清掉計時器；`onLongPress` 每次
 * 渲染都可以換，用到的是最新的那個。
 * The React wrapper of `createLongPress`.
 */

import { useEffect, useMemo, useRef } from 'react'
import { createLongPress, type LongPressController, type PressPoint } from './longPress'

/**
 * 長按控制器（見 `longPress.ts`）。The long press controller.
 * @param onLongPress - 長按觸發；回傳 false 表示沒有東西可長按。Called on a long press; false if nothing was there.
 * @returns 控制器，把它的方法接到元素的指標事件。The controller.
 */
export function useLongPress(onLongPress: (point: PressPoint) => boolean | void): LongPressController {
  const latest = useRef(onLongPress)
  useEffect(() => {
    latest.current = onLongPress
  })
  const controller = useMemo(() => createLongPress({ onLongPress: (point) => latest.current(point) }), [])
  useEffect(() => () => controller.dispose(), [controller])
  return controller
}
