/**
 * 網站的亮色／暗色主題（`docs/wip/theme_toggle_light_blue_FEAT_2026-11-28.md` D1–D3）。主題就是
 * `<html data-theme>` 上的一組 CSS 變數覆寫（`index.css`）；這裡只決定用哪一個、存在哪裡、怎麼切換。
 *
 * - 選擇存在 localStorage 的 `ft_theme`（JSON 字串，和 `useLocalStorage` 相同格式）：`light`、`dark`，或沒有存
 *   （跟著系統）。沒選過不寫回，系統切換深淺色時網站跟著變。
 * - `index.html` 的首屏腳本在 React 載入前先套同一個規則，避免先閃一下亮色；改這裡的鍵或規則要一起改那邊。
 *
 * The site's light/dark theme: which one applies, where the choice is stored, and how
 * switching animates. The theme itself is a set of CSS variables under `html[data-theme]`.
 */

/** 兩種主題。The two themes. */
export const THEMES = ['light', 'dark'] as const
export type Theme = (typeof THEMES)[number]

/** 使用者的選擇：其中一種主題，或跟著系統。The user's choice: a theme, or follow the system. */
export type ThemeChoice = Theme | 'system'

/** 存選擇的 localStorage 鍵（`index.html` 的首屏腳本也讀它）。The storage key, also read by index.html. */
export const THEME_KEY = 'ft_theme'

/**
 * 各主題的整頁底色（`--background`），給 `<meta name="theme-color">`：手機的狀態列、網址列與加到主畫面的 App
 * 跟著換色。改 `index.css` 的 `--background` 時一起改（`index.html` 首屏腳本裡的暗色值也是）。
 * Each theme's page colour for `<meta name="theme-color">`; keep in step with index.css and index.html.
 */
export const THEME_COLORS: Record<Theme, string> = { light: '#ffffff', dark: '#020817' }

/**
 * 沒有 View Transitions 時 `theme-transition` class 掛多久（毫秒）。必須 ≥ `index.css` 裡 `html.theme-transition`
 * 的過渡時間（300ms），否則過渡會在中途被切斷。
 * How long the fallback class stays on; at least the 300ms transition in index.css.
 */
export const THEME_TRANSITION_HOLD_MS = 350

/** 系統深色外觀的媒體查詢。The dark-appearance media query. */
export const DARK_QUERY = '(prefers-color-scheme: dark)'

/**
 * 把存的值整理成選擇：只認得 `light`、`dark`，其他（沒存、格式壞掉、舊值）都當作跟著系統。
 * Normalizes a stored value: anything but `light` or `dark` means follow the system.
 * @param stored - 存的值。The stored value.
 * @returns 選擇。The choice.
 */
export function parseThemeChoice(stored: unknown): ThemeChoice {
  return stored === 'light' || stored === 'dark' ? stored : 'system'
}

/**
 * 實際要套的主題。The theme that applies.
 * @param choice - 使用者的選擇。The choice.
 * @param systemDark - 系統目前是否為深色。Whether the system is dark.
 * @returns 主題。The theme.
 */
export function resolveTheme(choice: ThemeChoice, systemDark: boolean): Theme {
  if (choice !== 'system') return choice
  return systemDark ? 'dark' : 'light'
}

/**
 * 系統目前是否為深色（沒有 matchMedia 時當作亮色）。Whether the system prefers dark.
 * @returns 是否深色。Whether dark.
 */
export function systemPrefersDark(): boolean {
  return typeof window !== 'undefined' && !!window.matchMedia?.(DARK_QUERY).matches
}

/**
 * 把主題套到頁面：`<html data-theme>` 與 `<meta name="theme-color">`。重複套同一個主題沒有作用。
 * Applies a theme to the page: `html[data-theme]` and the theme-color meta tag.
 * @param theme - 主題。The theme.
 */
export function applyTheme(theme: Theme): void {
  const root = document.documentElement
  if (root.dataset.theme !== theme) root.dataset.theme = theme
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', THEME_COLORS[theme])
}

/**
 * 換主題時的過渡（D3）：支援 View Transitions 的瀏覽器整頁交叉淡入；不支援時 `html` 暫時加
 * `theme-transition`，顏色 300ms 過渡；系統設定減少動態效果時直接換。主題相同時直接執行 `change`。
 *
 * 過場被跳過（和其他過場撞在一起、分頁在背景）只少了動畫，主題已經換了，所以接住 `ready` 的 rejection。
 * `change` 本身拋錯時 `updateCallbackDone` 也會 reject，那個刻意不接，交給全域的錯誤處理，不會被吞掉。
 *
 * Runs `change` (which switches the theme) inside a whole-page cross-fade, a CSS colour
 * transition as a fallback, or instantly when the user prefers reduced motion.
 * @param from - 目前的主題。The current theme.
 * @param to - 換成的主題。The new theme.
 * @param change - 換主題的動作（同步）。Switches the theme, synchronously.
 */
export function transitionTheme(from: Theme, to: Theme, change: () => void): void {
  if (from === to || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
    change()
    return
  }
  const doc = document as Document & {
    startViewTransition?: (callback: () => void) => { ready: Promise<void> }
  }
  if (typeof doc.startViewTransition === 'function') {
    doc.startViewTransition(change).ready.catch(() => undefined)
    return
  }
  const root = document.documentElement
  root.classList.add('theme-transition')
  change()
  window.setTimeout(() => root.classList.remove('theme-transition'), THEME_TRANSITION_HOLD_MS)
}
