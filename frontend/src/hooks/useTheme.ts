import { useCallback, useEffect, useSyncExternalStore } from 'react'
import { flushSync } from 'react-dom'
import {
  DARK_QUERY,
  THEME_KEY,
  applyTheme,
  parseThemeChoice,
  resampleTopBar,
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

/** {@link useTheme} 的回傳值。What {@link useTheme} returns. */
export interface ThemeState {
  /** 使用者的選擇（含跟著系統）。The stored choice. */
  readonly choice: ThemeChoice
  /** 實際套用的主題。The theme in effect. */
  readonly theme: Theme
  /** 換選擇，播放切換過場。Changes the choice, animating the switch. */
  readonly setChoice: (next: ThemeChoice) => void
}

/** 讀存的選擇。Reads the stored choice. */
function readThemeChoice(): ThemeChoice {
  return parseThemeChoice(readStored<unknown>('local', THEME_KEY, null))
}

/** 存選擇：跟著系統就是沒有存（沒選過不寫回）。Stores a choice; "system" removes the key. */
function writeThemeChoice(choice: ThemeChoice): void {
  if (choice === 'system') removeStored('local', THEME_KEY)
  else writeStored('local', THEME_KEY, choice)
}

/** 最新一次切換的序號：過場的回調晚於下一次切換才執行時，舊的那次不寫入。The latest switch request. */
let latestRequest = 0
/** 還在等過場回調寫入的選擇，下一次切換以它當「目前」。A choice still waiting for its transition. */
let pendingChoice: ThemeChoice | null = null

/**
 * 網站主題的狀態（主題計畫書 D2、D4）：使用者的選擇、實際套用的主題，與切換函數。頂端列與偏好設定頁的切換按鈕
 * 共用；選擇存在 localStorage（`ft_theme`），各元件與各分頁同步。套用到頁面由 {@link useApplyTheme} 負責。
 *
 * 連續切換（例如按住方向鍵）時，View Transitions 的回調是非同步的：每次切換記一個序號，回調執行時已經有更新的
 * 切換就不寫入，最後一次的選擇一定是最後生效的那個。
 *
 * The site theme: the user's choice, the theme in effect, and a setter that animates the switch.
 * When switches overlap, only the latest one is written.
 * @returns 選擇、實際主題與切換函數。The choice, the applied theme and the setter.
 */
export function useTheme(): ThemeState {
  const [stored] = useLocalStorage<unknown>(THEME_KEY, null)
  const choice = parseThemeChoice(stored)
  const systemDark = useSyncExternalStore(subscribeSystem, systemPrefersDark, () => false)
  const theme = resolveTheme(choice, systemDark)

  const setChoice = useCallback((next: ThemeChoice) => {
    const request = ++latestRequest
    const current = pendingChoice ?? readThemeChoice()
    pendingChoice = next
    let colourChanged = false
    void transitionTheme(resolveTheme(current, systemPrefersDark()), resolveTheme(next, systemPrefersDark()), () => {
      // 已經有更新的切換：交給它寫入，這次不動（否則舊的選擇會蓋掉新的）
      if (request !== latestRequest) return
      pendingChoice = null
      // 在過場的回調裡同步換好：View Transitions 拍「之後」的畫面時，頁面與 React 都已經是新主題
      flushSync(() => writeThemeChoice(next))
      colourChanged = applyTheme(resolveTheme(next, systemPrefersDark()))
    }).then(() => {
      // 過場結束才處理：過場中隱藏標題列，會被拍進「之後」的畫面
      if (colourChanged) resampleTopBar()
    })
  }, [])

  return { choice, theme, setChoice }
}

/**
 * 把目前的主題套到頁面，選擇或系統外觀改變時跟著換（放在 App 一次）。首屏已由 `index.html` 套過，這裡負責之後的
 * 變化：其他分頁改了選擇、跟著系統時系統切換深淺色。同一分頁的切換已由 `setChoice` 在過場裡套好，這裡再套一次
 * 沒有作用（`applyTheme` 遇到同一個主題不改）。
 * Keeps the page on the current theme; mount once in App.
 */
export function useApplyTheme(): void {
  const { theme } = useTheme()
  useEffect(() => {
    // 其他分頁改了選擇、跟著系統換深淺色：沒有過場，換了顏色就直接讓手機重新取色
    if (applyTheme(theme)) resampleTopBar()
  }, [theme])
}
