/**
 * 主題樹的大綱（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D8）：由圖的 `nodes`／`links` 建出巢狀結構，
 * 交給共用的大綱（`@/features/outline`）畫。順序和圖一樣（連線的順序就是子節點由上到下的順序）。
 *
 * The outline of a topic tree: nested items built from the graph, drawn by the shared outline.
 */

import type { OutlineItem } from '@/features/outline'
import { ROOT_ID, linkEnd } from './layout'
import type { TopicTreeLink, TopicTreeNode } from './types'

/** 主題樹大綱的一項。A topic tree outline item. */
export type TopicOutlineItem = OutlineItem<TopicTreeNode>

/** 建好的大綱：根節點與它的子項目。The outline: the root and its items. */
export interface Outline {
  /** 根節點；資料裡沒有時為 null。The root, or null. */
  root: TopicTreeNode | null
  items: TopicOutlineItem[]
}

/** 主題樹節點的 id（給共用大綱用）。The id of a topic tree node. */
export const topicNodeId = (node: TopicTreeNode): string => node.id

/**
 * 由圖建出大綱；從根走不到的節點不列，同一個節點只列一次（防止資料有環）。
 * Builds the outline from the graph; unreachable nodes are left out and each node appears once.
 * @param nodes - 節點。The nodes.
 * @param links - 父指向子的連線，順序就是子節點的順序。Parent-to-child links, in display order.
 * @param rootId - 根節點 id。The root id.
 * @returns 大綱。The outline.
 */
export function buildOutline(nodes: TopicTreeNode[], links: TopicTreeLink[], rootId: string = ROOT_ID): Outline {
  const byId = new Map(nodes.map((node) => [node.id, node]))
  const root = byId.get(rootId) ?? null
  if (!root) return { root: null, items: [] }
  const children = new Map<string, string[]>()
  for (const link of links) {
    const source = linkEnd(link.source)
    const target = linkEnd(link.target)
    if (!byId.has(source) || !byId.has(target)) continue
    children.set(source, [...(children.get(source) ?? []), target])
  }
  const seen = new Set<string>([rootId])
  const build = (id: string): TopicOutlineItem[] =>
    (children.get(id) ?? [])
      .filter((kid) => {
        if (seen.has(kid)) return false
        seen.add(kid)
        return true
      })
      .map((kid) => ({ node: byId.get(kid)!, children: [] as TopicOutlineItem[] }))
      .map((item) => {
        item.children = build(item.node.id)
        return item
      })
  return { root, items: build(rootId) }
}
