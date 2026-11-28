import { useCallback, useEffect, useSyncExternalStore } from 'react'
import { flushSync } from 'react-dom'
import {
  DARK_QUERY,
  THEME_KEY,
  applyTheme,
  parseThemeChoice,
  resolveTheme,
  systemPrefersDark,
  transitionTheme,
  type Theme,
  type ThemeChoice,
} from '../lib/theme'
import { readStored, removeStored, useLocalStorage, writeStored } from './useStoredState'

/** 訂閱系統外觀的變化。Subscribes to appearance changes. */
function subscribeSystem(listener: () => void): () => void {
  if (typeof window === 'undefined' || !window.matchMedia) return () => {}
  const media = window.matchMedia(DARK_QUERY)
  media.addEventListener('change', listener)
  return () => media.removeEventListener('change', listener)
}

/**
 * 網站主題的狀態（D2、D4）：使用者的選擇、實際套用的主題，與切換函數。頂端列與偏好設定頁的切換按鈕共用；
 * 選擇存在 localStorage（`ft_theme`），各元件與各分頁同步。套用到頁面由 {@link useApplyTheme} 負責。
 *
 * The site theme: the user's choice, the theme in effect, and a setter that animates the switch.
 * @returns `{ choice, theme, setChoice }`。The choice, the applied theme and the setter.
 */
export function useTheme(): { choice: ThemeChoice; theme: Theme; setChoice: (next: ThemeChoice) => void } {
  const [stored] = useLocalStorage<unknown>(THEME_KEY, null)
  const choice = parseThemeChoice(stored)
  const systemDark = useSyncExternalStore(subscribeSystem, systemPrefersDark, () => false)
  const theme = resolveTheme(choice, systemDark)

  const setChoice = useCallback((next: ThemeChoice) => {
    const from = resolveTheme(parseThemeChoice(readStored<unknown>('local', THEME_KEY, null)), systemPrefersDark())
    const to = resolveTheme(next, systemPrefersDark())
    transitionTheme(from, to, () => {
      // 在過場的回調裡同步換好：View Transitions 拍「之後」的畫面時，頁面與 React 都已經是新主題
      flushSync(() => {
        if (next === 'system') removeStored('local', THEME_KEY)
        else writeStored('local', THEME_KEY, next)
      })
      applyTheme(to)
    })
  }, [])

  return { choice, theme, setChoice }
}

/**
 * 把目前的主題套到頁面，選擇或系統外觀改變時跟著換（放在 App 一次）。首屏已由 `index.html` 套過，這裡負責之後的
 * 變化：其他分頁改了選擇、跟著系統時系統切換深淺色。
 * Keeps the page on the current theme; mount once in App.
 */
export function useApplyTheme(): void {
  const { theme } = useTheme()
  useEffect(() => {
    applyTheme(theme)
  }, [theme])
}
