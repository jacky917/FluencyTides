/**
 * オーバービュー（總覽）：每個分頁一列，左邊分頁卡、右邊該分頁的第一個節點（flowchart_spec §6）。
 * The overview: one row per tab with its card and first node.
 */

import type { ReactNode } from 'react'
import type { GraphTheme } from '../../../core/theme'
import { localizedTitle, renderType, type NodeState, type StoryGraph, type StoryNode } from '../core/types'
import type { NodeRenderer } from './nodeRenderers'

/** {@link Overview} 的 props。Props of {@link Overview}. */
export interface OverviewProps {
  graph: StoryGraph
  theme: GraphTheme
  renderers: Record<string, NodeRenderer>
  lang?: string
  badges?: Record<string, ReactNode>
  nodeState?: (node: StoryNode) => NodeState
  decorations?: (node: StoryNode) => ReactNode
  /**
   * 以整個分頁計的疊加物（例如整條路線的卡片數）；有給時取代該列節點的 `decorations`，因為那一列代表整個分頁，
   * 只算第一個節點會誤導。Per-tab decorations; replace the first node's when given.
   */
  tabDecorations?: (tab: string) => ReactNode
  onOpen: (tab: string) => void
}

/**
 * 總覽。The overview.
 * @param props - 見 {@link OverviewProps}。See {@link OverviewProps}.
 * @returns 總覽 JSX。Overview JSX.
 */
export function Overview({
  graph, theme, renderers, lang, badges, nodeState, decorations, tabDecorations, onOpen,
}: OverviewProps) {
  const byKey = new Map(graph.nodes.map((n) => [n.key, n]))
  const tabs = [...graph.tabs].sort((a, b) => a.order - b.order)
  const known = Object.keys(renderers)
  return (
    <div className="sf-overview">
      {tabs.map((tab) => {
        const node = byKey.get(tab.start)
        const lines = graph.nodes.filter((n) => n.tab === tab.key).reduce((s, n) => s + (n.line_count ?? 0), 0)
        const avatar = tab.avatar ? theme.assets.tabAvatars?.[tab.avatar] : undefined
        const type = node ? renderType(node.type, known) : 'scene'
        const Renderer = renderers[type]
        const decoration = tabDecorations ? tabDecorations(tab.key) : node ? decorations?.(node) : null
        return (
          <div key={tab.key} className="sf-overview__row" data-tab={tab.key}>
            <button type="button" className="sf-tab sf-overview__tab" onClick={() => onOpen(tab.key)}>
              {avatar && <img className="sf-tab__avatar" src={avatar} alt="" draggable={false} />}
              <span className="sf-tab__title">{localizedTitle(tab, lang)}</span>
              {badges?.[tab.key] != null && <span className="sf-tab__badge">{badges[tab.key]}</span>}
            </button>
            {node && (
              // 疊加物放在節點框外面（框可能有 mask／filter／opacity），以外層定位
              <div className="sf-overview__slot">
                <div
                  className={`sf-node sf-node--${type} sf-overview__node`}
                  data-type={node.type}
                  data-state={nodeState?.(node) ?? 'normal'}
                  role="button"
                  tabIndex={0}
                  onClick={() => onOpen(tab.key)}
                  onKeyDown={(e) => e.key === 'Enter' && onOpen(tab.key)}
                  title={`${localizedTitle(node, lang)} · ${lines.toLocaleString()} 句`}
                >
                  <Renderer node={node} title={localizedTitle(node, lang)} state="normal" selected={false}
                    onPath={false} narrow={false} theme={theme} graph={graph} lang={lang} />
                </div>
                {decoration && (
                  <span className="sf-node__decorations" aria-hidden="true" data-state={nodeState?.(node) ?? 'normal'}>
                    {decoration}
                  </span>
                )}
              </div>
            )}
            <span className="sf-overview__meta">{lines.toLocaleString()} 句</span>
          </div>
        )
      })}
    </div>
  )
}
