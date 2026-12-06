/**
 * 捲動控制：▲ 到最上面、▼ 到最下面（flowchart_spec §7；2026-12-06 起三款遊戲統一只留這兩個）。
 * Scroll controls: jump to the top or the bottom of the flowchart.
 * 有主題素材（`assets.scrollButtons`）時按鈕顯示圖片，否則顯示文字符號。
 */

import type { GraphTheme } from '../../../core/theme'

/** 捲動的目的地。Where a scroll button goes. */
export type ScrollEdge = 'top' | 'bottom'

/** {@link ScrollControls} 的 props。Props of {@link ScrollControls}. */
export interface ScrollControlsProps {
  theme: GraphTheme
  onScrollTo: (edge: ScrollEdge) => void
}

const BUTTONS: ReadonlyArray<{ id: ScrollEdge; label: string; glyph: string }> = [
  { id: 'top', label: '到最上面', glyph: '▲' },
  { id: 'bottom', label: '到最下面', glyph: '▼' },
]

/**
 * 捲動控制。The scroll controls.
 * @param props - 見 {@link ScrollControlsProps}。See {@link ScrollControlsProps}.
 * @returns 按鈕列。The buttons.
 */
export function ScrollControls({ theme, onScrollTo }: ScrollControlsProps) {
  return (
    <div className="sf-scroll" role="group" aria-label="捲動">
      {BUTTONS.map((b) => {
        const img = theme.assets.scrollButtons?.[b.id]
        return (
          <button key={b.id} type="button" className={`sf-scroll__button sf-scroll__button--${b.id}`}
            title={b.label} aria-label={b.label} onClick={() => onScrollTo(b.id)}>
            {img ? <img src={img} alt="" draggable={false} /> : b.glyph}
          </button>
        )
      })}
    </div>
  )
}
