import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  THEME_COLORS,
  THEME_KEY,
  THEME_TRANSITION_HOLD_MS,
  applyTheme,
  parseThemeChoice,
  resolveTheme,
  transitionTheme,
} from './theme'

/** 讀 frontend/ 下的檔案（測試環境是 node，直接讀原始檔）。Reads a file under frontend/. */
function readFrontendFile(path: string): string {
  return readFileSync(fileURLToPath(new URL(`../../${path}`, import.meta.url)), 'utf-8')
}

describe('parseThemeChoice', () => {
  it('keeps an explicit light or dark choice', () => {
    expect(parseThemeChoice('light')).toBe('light')
    expect(parseThemeChoice('dark')).toBe('dark')
  })

  it('reads the explicit "system" value as following the system', () => {
    expect(parseThemeChoice('system')).toBe('system')
  })

  it('treats a missing, unknown or malformed value as following the system', () => {
    expect(parseThemeChoice(null)).toBe('system')
    expect(parseThemeChoice(undefined)).toBe('system')
    expect(parseThemeChoice('sepia')).toBe('system')
    expect(parseThemeChoice(1)).toBe('system')
  })
})

describe('resolveTheme', () => {
  it('uses the explicit choice whatever the system says', () => {
    expect(resolveTheme('light', true)).toBe('light')
    expect(resolveTheme('dark', false)).toBe('dark')
  })

  it('follows the system when nothing was chosen', () => {
    expect(resolveTheme('system', true)).toBe('dark')
    expect(resolveTheme('system', false)).toBe('light')
  })
})

describe('applyTheme', () => {
  afterEach(() => vi.unstubAllGlobals())

  // 測試環境是 node：只做出 applyTheme 用到的部分
  const setup = (metaContent: string | null) => {
    const meta = metaContent === null ? null : { content: metaContent }
    const root = { dataset: {} as Record<string, string> }
    vi.stubGlobal('document', {
      documentElement: root,
      querySelector: () =>
        meta && {
          getAttribute: () => meta.content,
          setAttribute: (_name: string, value: string) => {
            meta.content = value
          },
        },
    })
    const history = { state: { idx: 3 }, replaceState: vi.fn() }
    vi.stubGlobal('window', { history })
    return { meta, root, history }
  }

  it('sets the theme and page colour, then nudges the browser with a no-op replaceState', () => {
    const { meta, root, history } = setup(THEME_COLORS.light)
    applyTheme('dark')
    expect(root.dataset.theme).toBe('dark')
    expect(meta?.content).toBe(THEME_COLORS.dark)
    // 狀態原樣放回、不帶網址：歷史紀錄與網址都不變
    expect(history.replaceState).toHaveBeenCalledWith({ idx: 3 }, '')
  })

  it('leaves history alone when the page colour is already right', () => {
    const { history } = setup(THEME_COLORS.dark)
    applyTheme('dark')
    expect(history.replaceState).not.toHaveBeenCalled()
  })

  it('still sets the theme when the theme-color tag is missing', () => {
    const { root, history } = setup(null)
    applyTheme('dark')
    expect(root.dataset.theme).toBe('dark')
    expect(history.replaceState).not.toHaveBeenCalled()
  })
})

describe('transitionTheme', () => {
  const classes = new Set<string>()
  let reducedMotion = false

  /** 放一個最小的 window 與 document；`viewTransition` 給的話就模擬支援 View Transitions。 */
  function stubPage(viewTransition?: (change: () => void) => unknown) {
    vi.stubGlobal('window', {
      matchMedia: (query: string) => ({ matches: query.includes('reduced-motion') && reducedMotion }),
      setTimeout: (callback: () => void, ms: number) => setTimeout(callback, ms),
      clearTimeout: (id: ReturnType<typeof setTimeout>) => clearTimeout(id),
    })
    vi.stubGlobal('document', {
      documentElement: {
        classList: { add: (name: string) => classes.add(name), remove: (name: string) => classes.delete(name) },
      },
      ...(viewTransition ? { startViewTransition: viewTransition } : {}),
    })
  }

  beforeEach(() => {
    vi.useFakeTimers()
    classes.clear()
    reducedMotion = false
  })

  afterEach(() => {
    vi.runOnlyPendingTimers()
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('switches at once, without the transition class, when the theme does not change', () => {
    stubPage()
    const change = vi.fn()
    transitionTheme('dark', 'dark', change)
    expect(change).toHaveBeenCalledOnce()
    expect(classes.has('theme-transition')).toBe(false)
  })

  it('switches at once when the user prefers reduced motion', () => {
    reducedMotion = true
    stubPage()
    const change = vi.fn()
    transitionTheme('light', 'dark', change)
    expect(change).toHaveBeenCalledOnce()
    expect(classes.has('theme-transition')).toBe(false)
  })

  it('hands the switch to a view transition and tolerates a skipped one', async () => {
    const started: (() => void)[] = []
    stubPage((change) => {
      started.push(change)
      return { ready: Promise.reject(new Error('skipped')), updateCallbackDone: Promise.resolve() }
    })
    const change = vi.fn()
    transitionTheme('light', 'dark', change)
    expect(started).toEqual([change])
    expect(classes.has('theme-transition')).toBe(false)
    // ready 的 rejection 被接住：不會變成 unhandled rejection（vitest 會讓測試失敗）
    await Promise.resolve()
  })

  it('reports a failing switch inside a view transition once, with the target theme', async () => {
    const error = new Error('render failed')
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {})
    stubPage(() => ({ ready: Promise.reject(error), updateCallbackDone: Promise.reject(error) }))
    transitionTheme('light', 'dark', vi.fn())
    await Promise.resolve()
    await Promise.resolve()
    expect(consoleError).toHaveBeenCalledOnce()
    expect(String(consoleError.mock.calls[0][0])).toContain('dark')
    consoleError.mockRestore()
  })

  it('keeps the fallback class on through the colour transition, then removes it', () => {
    stubPage()
    let classDuringChange = false
    transitionTheme('light', 'dark', () => {
      classDuringChange = classes.has('theme-transition')
    })
    expect(classDuringChange).toBe(true)
    vi.advanceTimersByTime(THEME_TRANSITION_HOLD_MS - 1)
    expect(classes.has('theme-transition')).toBe(true)
    vi.advanceTimersByTime(1)
    expect(classes.has('theme-transition')).toBe(false)
  })

  it('still removes the fallback class when the switch throws', () => {
    stubPage()
    expect(() =>
      transitionTheme('light', 'dark', () => {
        throw new Error('render failed')
      }),
    ).toThrow('render failed')
    vi.advanceTimersByTime(THEME_TRANSITION_HOLD_MS)
    expect(classes.has('theme-transition')).toBe(false)
  })

  it('does not cut a second switch short with the first one’s timer', () => {
    stubPage()
    transitionTheme('light', 'dark', vi.fn())
    vi.advanceTimersByTime(200)
    transitionTheme('dark', 'light', vi.fn())
    // 第一次的計時器本來在 350ms 到期；第二次的過渡要到 200 + 350ms 才結束
    vi.advanceTimersByTime(THEME_TRANSITION_HOLD_MS - 100)
    expect(classes.has('theme-transition')).toBe(true)
    vi.advanceTimersByTime(100)
    expect(classes.has('theme-transition')).toBe(false)
  })
})

describe('first-paint script in index.html', () => {
  const html = readFrontendFile('index.html')
  const script = /<script>\s*([\s\S]*?)<\/script>/.exec(html)?.[1] ?? ''

  /** 執行首屏腳本，傳入假的瀏覽器物件。Runs the inline script against fake browser objects. */
  function runScript({
    stored,
    systemDark,
    storageThrows = false,
    withMatchMedia = true,
    withMeta = true,
  }: {
    stored: string | null
    systemDark: boolean
    storageThrows?: boolean
    withMatchMedia?: boolean
    withMeta?: boolean
  }) {
    const meta = { content: '', setAttribute: (_: string, value: string) => (meta.content = value) }
    const dataset: Record<string, string> = {}
    const keys: string[] = []
    const localStorage = {
      getItem: (key: string) => {
        keys.push(key)
        if (storageThrows) throw new Error('SecurityError')
        return stored
      },
    }
    const matchMedia = withMatchMedia ? (query: string) => ({ matches: systemDark && query.includes('dark') }) : undefined
    const document = { documentElement: { dataset }, querySelector: () => (withMeta ? meta : null) }
    const console = { warn: vi.fn() }
    new Function('window', 'localStorage', 'matchMedia', 'document', 'console', script)(
      { matchMedia },
      localStorage,
      matchMedia,
      document,
      console,
    )
    return { theme: dataset.theme, metaContent: meta.content, keys, warned: console.warn.mock.calls.length > 0 }
  }

  /** 同一個值經 theme.ts 的規則該得到的主題。The theme theme.ts would pick. */
  function expected(stored: string | null, systemDark: boolean) {
    let value: unknown = null
    try {
      value = JSON.parse(stored as string)
    } catch {
      value = null
    }
    return resolveTheme(parseThemeChoice(value), systemDark)
  }

  it('is found in the page', () => {
    expect(script).toContain('dataset.theme')
  })

  it('picks the same theme as lib/theme.ts for every stored value', () => {
    for (const stored of [null, '"light"', '"dark"', '"system"', '"sepia"', '{broken', '1']) {
      for (const systemDark of [true, false]) {
        const result = runScript({ stored, systemDark })
        expect(result.theme, `stored ${stored}, system dark ${systemDark}`).toBe(expected(stored, systemDark))
        expect(result.keys).toEqual([THEME_KEY])
        // 暗色時把狀態列換成暗色底色；亮色維持 meta 的初值
        expect(result.metaContent).toBe(result.theme === 'dark' ? THEME_COLORS.dark : '')
      }
    }
  })

  it('follows the system and warns when the stored theme cannot be read', () => {
    const result = runScript({ stored: '"light"', systemDark: true, storageThrows: true })
    expect(result.theme).toBe('dark')
    expect(result.warned).toBe(true)
  })

  it('falls back to light without throwing when matchMedia is missing', () => {
    expect(runScript({ stored: null, systemDark: true, withMatchMedia: false }).theme).toBe('light')
  })

  it('keeps an explicit choice when the theme-color meta tag is missing', () => {
    expect(runScript({ stored: '"dark"', systemDark: false, withMeta: false }).theme).toBe('dark')
  })

  it('starts the theme-color meta tag at the light page colour', () => {
    expect(html).toMatch(new RegExp(`<meta name="theme-color" content="${THEME_COLORS.light}"`))
  })
})

describe('page colours stay in step', () => {
  /** shadcn 的 HSL 三元值（例如 `222.2 84% 4.9%`）換成 #rrggbb。Converts an HSL triple to hex. */
  function hslToHex(triple: string): string {
    const [h, s, l] = triple.split(/\s+/).map((part) => parseFloat(part))
    const a = (s / 100) * Math.min(l / 100, 1 - l / 100)
    const channel = (n: number) => {
      const k = (n + h / 30) % 12
      const value = l / 100 - a * Math.max(-1, Math.min(k - 3, 9 - k, 1))
      return Math.round(value * 255).toString(16).padStart(2, '0')
    }
    return `#${channel(0)}${channel(8)}${channel(4)}`
  }

  /** 取出某個選擇器區塊裡的 `--background`。Reads `--background` inside a selector block. */
  function backgroundIn(css: string, selector: string): string {
    const start = css.indexOf(`${selector} {`)
    expect(start, selector).toBeGreaterThanOrEqual(0)
    const block = css.slice(start, css.indexOf('}', start))
    return /--background:\s*([^;]+);/.exec(block)?.[1].trim() ?? ''
  }

  const css = readFrontendFile('src/index.css')

  it('matches THEME_COLORS with the --background of each theme in index.css', () => {
    expect(hslToHex(backgroundIn(css, ':root'))).toBe(THEME_COLORS.light)
    expect(hslToHex(backgroundIn(css, "html[data-theme='dark']"))).toBe(THEME_COLORS.dark)
  })

  it('holds the fallback class at least as long as the colour transition in index.css', () => {
    const block = css.slice(css.indexOf('html.theme-transition'))
    const durations = [...block.slice(0, block.indexOf('}')).matchAll(/(\d+)ms/g)].map((match) => Number(match[1]))
    expect(durations.length).toBeGreaterThan(0)
    expect(Math.max(...durations)).toBeLessThanOrEqual(THEME_TRANSITION_HOLD_MS)
  })

  it('uses the light page colour in the web app manifest', () => {
    const manifest = JSON.parse(readFrontendFile('public/manifest.webmanifest')) as Record<string, string>
    expect(manifest.theme_color).toBe(THEME_COLORS.light)
    expect(manifest.background_color).toBe(THEME_COLORS.light)
  })
})
