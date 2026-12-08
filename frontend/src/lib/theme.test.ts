import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  THEME_COLORS,
  THEME_KEY,
  THEME_TRANSITION_HOLD_MS,
  TOP_BAR_ATTR,
  TOP_BAR_SPACER_ATTR,
  applyTheme,
  parseThemeChoice,
  resampleTopBar,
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
    return { meta, root }
  }

  it('sets the theme and page colour, and reports that the colour changed', () => {
    const { meta, root } = setup(THEME_COLORS.light)
    expect(applyTheme('dark')).toBe(true)
    expect(root.dataset.theme).toBe('dark')
    expect(meta?.content).toBe(THEME_COLORS.dark)
  })

  it('reports no change when the page colour is already right', () => {
    setup(THEME_COLORS.dark)
    expect(applyTheme('dark')).toBe(false)
  })

  it('still sets the theme when the theme-color tag is missing', () => {
    const { root } = setup(null)
    expect(applyTheme('dark')).toBe(false)
    expect(root.dataset.theme).toBe('dark')
  })
})

describe('resampleTopBar', () => {
  afterEach(() => vi.unstubAllGlobals())

  /** 假的元素：只有 resampleTopBar 用到的部分。A fake element. */
  const element = (attributes: string[] = [], next: unknown = null) => ({
    style: { display: '' },
    nextElementSibling: next,
    hasAttribute: (name: string) => attributes.includes(name),
  })

  it('hides the bar for two frames behind its placeholder, then restores both', () => {
    const spacer = element([TOP_BAR_SPACER_ATTR])
    const bar = element([TOP_BAR_ATTR], spacer)
    let selector = ''
    vi.stubGlobal('document', {
      querySelectorAll: (query: string) => {
        selector = query
        return [bar]
      },
    })
    const frames: (() => void)[] = []
    vi.stubGlobal('window', { requestAnimationFrame: (callback: () => void) => frames.push(callback) })

    resampleTopBar()
    expect(selector).toBe(`[${TOP_BAR_ATTR}]`)
    expect([bar.style.display, spacer.style.display]).toEqual(['none', 'block'])
    frames.shift()?.()
    // 只過一個畫格還不能顯示：隱藏的狀態要先真的畫出來（實測只隱藏一個畫格無效）
    expect([bar.style.display, spacer.style.display]).toEqual(['none', 'block'])
    frames.shift()?.()
    expect([bar.style.display, spacer.style.display]).toEqual(['', ''])
  })

  it('leaves the next element alone when it is not a placeholder', () => {
    const other = element()
    const bar = element([TOP_BAR_ATTR], other)
    vi.stubGlobal('document', { querySelectorAll: () => [bar] })
    vi.stubGlobal('window', { requestAnimationFrame: () => 0 })
    resampleTopBar()
    expect(bar.style.display).toBe('none')
    expect(other.style.display).toBe('')
  })

  it('does nothing when the page has no marked bar', () => {
    vi.stubGlobal('document', { querySelectorAll: () => [] })
    const requestAnimationFrame = vi.fn()
    vi.stubGlobal('window', { requestAnimationFrame })
    resampleTopBar()
    expect(requestAnimationFrame).not.toHaveBeenCalled()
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
      return {
        ready: Promise.reject(new Error('skipped')),
        updateCallbackDone: Promise.resolve(),
        finished: Promise.resolve(),
      }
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
    stubPage(() => ({
      ready: Promise.reject(error),
      updateCallbackDone: Promise.reject(error),
      finished: Promise.reject(error),
    }))
    // 失敗時照樣完成（不 reject），之後讓頂端重新取色的步驟才不會卡住
    await expect(transitionTheme('light', 'dark', vi.fn())).resolves.toBeUndefined()
    await Promise.resolve()
    await Promise.resolve()
    expect(consoleError).toHaveBeenCalledOnce()
    expect(String(consoleError.mock.calls[0][0])).toContain('dark')
    consoleError.mockRestore()
  })

  it('settles once the view transition has finished', async () => {
    let finish = () => {}
    stubPage(() => ({
      ready: Promise.resolve(),
      updateCallbackDone: Promise.resolve(),
      finished: new Promise<void>((resolve) => {
        finish = resolve
      }),
    }))
    let settled = false
    void transitionTheme('light', 'dark', vi.fn()).then(() => {
      settled = true
    })
    await Promise.resolve()
    expect(settled).toBe(false)
    finish()
    await vi.waitFor(() => expect(settled).toBe(true))
  })

  it('settles at once when switching without a transition', async () => {
    reducedMotion = true
    stubPage()
    await expect(transitionTheme('light', 'dark', vi.fn())).resolves.toBeUndefined()
  })

  it('settles after the fallback colour transition', async () => {
    stubPage()
    let settled = false
    void transitionTheme('light', 'dark', vi.fn()).then(() => {
      settled = true
    })
    await vi.advanceTimersByTimeAsync(THEME_TRANSITION_HOLD_MS - 1)
    expect(settled).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(settled).toBe(true)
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
