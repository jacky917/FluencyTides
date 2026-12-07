/**
 * 主題樹的大綱清單（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D8）：由圖的 `nodes`／`links` 建出巢狀結構，
 * 再依展開狀態攤平成要畫的列。順序和圖一樣（連線的順序就是子節點由上到下的順序）。
 *
 * The outline of a topic tree: nested items built from the graph, flattened into rows by the open state.
 */

import { ROOT_ID, linkEnd } from './layout'
import type { TopicTreeLink, TopicTreeNode } from './types'

/** 大綱的一項：節點與畫出來的子項目。An outline item. */
export interface OutlineItem {
  node: TopicTreeNode
  children: OutlineItem[]
}

/** 建好的大綱：根節點與它的子項目。The outline: the root and its items. */
export interface Outline {
  /** 根節點；資料裡沒有時為 null。The root, or null. */
  root: TopicTreeNode | null
  items: OutlineItem[]
}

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
  const build = (id: string): OutlineItem[] =>
    (children.get(id) ?? [])
      .filter((kid) => {
        if (seen.has(kid)) return false
        seen.add(kid)
        return true
      })
      .map((kid) => ({ node: byId.get(kid)!, children: [] as OutlineItem[] }))
      .map((item) => {
        item.children = build(item.node.id)
        return item
      })
  return { root, items: build(rootId) }
}

/** 畫出來的一列：項目、縮排層級與是否展開。A drawn row. */
export interface OutlineRow {
  item: OutlineItem
  /** 縮排層級（根的子項目為 0）。The indent level. */
  depth: number
  /** 有子項目而且展開著。Whether its children are shown. */
  open: boolean
}

/**
 * 依展開狀態攤平成列：收起的項目底下的列不畫。Flattens the outline by the open state.
 * @param items - 大綱的項目。The items.
 * @param open - 展開著的節點 id。The open node ids.
 * @returns 要畫的列。The rows.
 */
export function visibleRows(items: OutlineItem[], open: ReadonlySet<string>): OutlineRow[] {
  const rows: OutlineRow[] = []
  const walk = (list: OutlineItem[], depth: number) => {
    for (const item of list) {
      const isOpen = item.children.length > 0 && open.has(item.node.id)
      rows.push({ item, depth, open: isOpen })
      if (isOpen) walk(item.children, depth + 1)
    }
  }
  walk(items, 0)
  return rows
}

/**
 * 所有能在列內展開的項目（有畫出來的子項目），給「全部展開」用。The ids of every item with children.
 * @param items - 大綱的項目。The items.
 * @returns 節點 id。The ids.
 */
export function expandableIds(items: OutlineItem[]): string[] {
  const ids: string[] = []
  const walk = (list: OutlineItem[]) => {
    for (const item of list) {
      if (item.children.length === 0) continue
      ids.push(item.node.id)
      walk(item.children)
    }
  }
  walk(items)
  return ids
}
