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
 * 跟著換色。改 `index.css` 的 `--background` 時一起改：`index.html`（meta 的初值與首屏腳本裡的暗色值）、
 * `public/manifest.webmanifest`（亮色）也是；`theme.test.ts` 會比對這幾處。
 * Each theme's page colour for `<meta name="theme-color">`; kept in step with index.css,
 * index.html and the manifest, which theme.test.ts checks.
 */
export const THEME_COLORS = { light: '#ffffff', dark: '#020817' } as const satisfies Record<Theme, string>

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
  // 以 THEMES 判斷：之後加主題時這裡跟著認得，不會被當成跟著系統
  return (THEMES as readonly unknown[]).includes(stored) ? (stored as Theme) : 'system'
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
 *
 * iOS 的 Chrome 只在導航時重新讀 theme-color：網頁中途改了它，頂端（狀態列後面）還是舊顏色，要等到下一次
 * 上一頁／下一頁才跟上。所以顏色真的換了時，補一次網址與歷史狀態都不變的 `replaceState`，讓它當成同一頁的
 * 導航重新取色（React Router 不聽 `replaceState`，畫面不受影響）。
 *
 * Applies a theme to the page: `html[data-theme]` and the theme-color meta tag. When the colour changes, a
 * no-op `replaceState` makes Chrome on iOS, which only reads theme-color on navigation, pick it up.
 * @param theme - 主題。The theme.
 */
export function applyTheme(theme: Theme): void {
  const root = document.documentElement
  if (root.dataset.theme !== theme) root.dataset.theme = theme
  const meta = document.querySelector('meta[name="theme-color"]')
  const color = THEME_COLORS[theme]
  if (!meta || meta.getAttribute('content') === color) return
  meta.setAttribute('content', color)
  window.history.replaceState(window.history.state, '')
}

/** 降級過渡拿掉 `theme-transition` 的計時器；連續切換時只留最後一次的。The pending removal timer. */
let transitionHold: number | undefined

/**
 * 換主題時的過渡（D3）：支援 View Transitions 的瀏覽器整頁交叉淡入；不支援時 `html` 暫時加
 * `theme-transition`，顏色 300ms 過渡；系統設定減少動態效果時直接換。主題相同時直接執行 `change`。
 *
 * - 過場被跳過（和其他過場撞在一起、分頁在背景）只少了動畫，`change` 照樣會執行，所以 `ready` 的 rejection
 *   接住不管。
 * - `change` 本身拋錯時 `ready` 與 `updateCallbackDone` 都會帶著同一個錯誤 reject：在 `updateCallbackDone`
 *   記一次（附上是哪次切換），不會被吞掉，也不會出現兩次 Uncaught (in promise)。
 * - 降級過渡：`change` 拋錯時也照樣排上拿掉 class（不然它的 `!important` 過渡會一直蓋著全站）；連續切換時
 *   前一次的計時器作廢，不會在後一次過渡中途就拿掉。
 *
 * Runs `change` (which switches the theme) inside a whole-page cross-fade, a CSS colour
 * transition as a fallback, or instantly when the user prefers reduced motion.
 * @param from - 目前的主題。The current theme.
 * @param to - 換成的主題。The new theme.
 * @param change - 換主題的動作（同步；過場會在拍完「之前」的畫面後呼叫它）。Switches the theme, synchronously.
 */
export function transitionTheme(from: Theme, to: Theme, change: () => void): void {
  if (from === to || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
    change()
    return
  }
  if (typeof document.startViewTransition === 'function') {
    const transition = document.startViewTransition(change)
    transition.ready.catch(() => undefined)
    transition.updateCallbackDone.catch((error: unknown) => {
      console.error(`[theme] 換成 ${to} 主題時出錯（View Transition 的回調）：`, error)
    })
    return
  }
  const root = document.documentElement
  root.classList.add('theme-transition')
  try {
    change()
  } finally {
    if (transitionHold !== undefined) window.clearTimeout(transitionHold)
    transitionHold = window.setTimeout(() => {
      transitionHold = undefined
      root.classList.remove('theme-transition')
    }, THEME_TRANSITION_HOLD_MS)
  }
}
