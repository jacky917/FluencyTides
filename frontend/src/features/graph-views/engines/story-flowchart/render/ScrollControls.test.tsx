import { isValidElement, type ReactElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { DEFAULT_THEME } from '../../../core/theme'
import { ScrollControls } from './ScrollControls'
import { BUTTONS, scrollTarget } from './scrollEdges'

type ButtonProps = { onClick: () => void; title: string }

/** 元件回傳的按鈕元素。The button elements the component returns. */
function buttons(onScrollTo: (edge: 'top' | 'bottom') => void): ReactElement<ButtonProps>[] {
  const root = ScrollControls({ theme: DEFAULT_THEME, onScrollTo }) as ReactElement<{ children: unknown[] }>
  return root.props.children.filter(isValidElement) as ReactElement<ButtonProps>[]
}

describe('ScrollControls', () => {
  it('shows only ▲ to the top and ▼ to the bottom', () => {
    expect(BUTTONS.map((b) => [b.id, b.glyph])).toEqual([['top', '▲'], ['bottom', '▼']])
    const html = renderToStaticMarkup(<ScrollControls theme={DEFAULT_THEME} onScrollTo={() => {}} />)
    expect(html.match(/<button/g)).toHaveLength(2)
    expect(html).toContain('到最上面')
    expect(html).toContain('到最下面')
  })

  it('reports the edge of the clicked button', () => {
    const onScrollTo = vi.fn()
    const [up, down] = buttons(onScrollTo)
    up.props.onClick()
    down.props.onClick()
    expect(onScrollTo.mock.calls).toEqual([['top'], ['bottom']])
  })

  it('turns an edge into a scroll position', () => {
    expect(scrollTarget('top', 5000)).toBe(0)
    expect(scrollTarget('bottom', 5000)).toBe(5000)
    expect(scrollTarget('bottom', 0)).toBe(0)
  })
})
