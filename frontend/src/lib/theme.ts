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
 * Applies a theme to the page: `html[data-theme]` and the theme-color meta tag.
 * @param theme - 主題。The theme.
 * @returns 整頁底色有沒有換（換了才需要 {@link resampleTopBar}）。Whether the page colour changed.
 */
export function applyTheme(theme: Theme): boolean {
  const root = document.documentElement
  if (root.dataset.theme !== theme) root.dataset.theme = theme
  const meta = document.querySelector('meta[name="theme-color"]')
  const color = THEME_COLORS[theme]
  if (!meta || meta.getAttribute('content') === color) return false
  meta.setAttribute('content', color)
  return true
}

/** 標記頂端固定標題列的屬性（{@link resampleTopBar} 找它）。Marks the sticky top bar. */
export const TOP_BAR_ATTR = 'data-top-bar'

/**
 * 標記標題列佔位的屬性：緊接在標題列後面、同樣高度、平常隱藏；標題列暫時隱藏時顯示，下面的內容才不會往上跳。
 * Marks the bar's placeholder, right after it, shown while the bar is hidden so the content does not jump.
 */
export const TOP_BAR_SPACER_ATTR = 'data-top-bar-spacer'

/**
 * 讓手機重新取頂端標題列的顏色：把標記了 {@link TOP_BAR_ATTR} 的元素隱藏兩個畫格再顯示，期間由緊接在後面的
 * 佔位（{@link TOP_BAR_SPACER_ATTR}）頂替它的位置。
 *
 * 新版 iOS（Safari 與同樣用 WebKit 的 Chrome）頂端狀態列後面的顏色取自固定在頂端的標題列，不看
 * theme-color；標題列換色後它不會重新取色，要等到導航（例如上一頁）才跟上。實機測過（2026-12-08，iOS
 * Chrome）：
 * - 有效：暫時隱藏（`display: none`）兩個畫格、標題列改成不透明、暫停模糊兩個畫格。隱藏加佔位的體驗最好，
 *   後兩者明顯較差。
 * - 無效：只改 theme-color、`replaceState`、換成新元素、暫時取消固定、`visibility` 或透明度設成 0、只隱藏
 *   一個畫格。
 *
 * Makes iOS resample the sticky top bar's colour, which it uses for the status-bar area and does not refresh
 * on its own, by hiding the bar for two frames behind a same-sized placeholder.
 */
export function resampleTopBar(): void {
  const bars = Array.from(document.querySelectorAll<HTMLElement>(`[${TOP_BAR_ATTR}]`))
  if (bars.length === 0) return
  const spacers = bars
    .map((bar) => bar.nextElementSibling)
    .filter((next): next is HTMLElement => next !== null && next.hasAttribute(TOP_BAR_SPACER_ATTR) && 'style' in next)
  bars.forEach((bar) => {
    bar.style.display = 'none'
  })
  spacers.forEach((spacer) => {
    spacer.style.display = 'block'
  })
  // 兩個畫格：第一個畫格隱藏的狀態才會真的畫出來（實測只隱藏一個畫格無效）
  window.requestAnimationFrame(() =>
    window.requestAnimationFrame(() => {
      bars.forEach((bar) => {
        bar.style.display = ''
      })
      spacers.forEach((spacer) => {
        spacer.style.display = ''
      })
    }),
  )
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
 * @returns 新主題完全顯示（過場或顏色過渡結束）時完成；過場失敗或被跳過也照樣完成。
 *   Settles once the new theme is fully on screen, also when the transition fails or is skipped.
 */
export function transitionTheme(from: Theme, to: Theme, change: () => void): Promise<void> {
  if (from === to || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
    change()
    return Promise.resolve()
  }
  if (typeof document.startViewTransition === 'function') {
    const transition = document.startViewTransition(change)
    transition.ready.catch(() => undefined)
    transition.updateCallbackDone.catch((error: unknown) => {
      console.error(`[theme] 換成 ${to} 主題時出錯（View Transition 的回調）：`, error)
    })
    // 錯誤已在 updateCallbackDone 記過，這裡只等它結束
    return transition.finished.then(
      () => undefined,
      () => undefined,
    )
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
  // 各次切換各自計時：連續切換時前一次的 class 計時器會被作廢，這裡不受影響
  return new Promise((resolve) => window.setTimeout(resolve, THEME_TRANSITION_HOLD_MS))
}
