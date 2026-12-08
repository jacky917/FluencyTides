/**
 * 大綱的樹狀結構（`docs/wip/outline_shared_component_FEAT_2026-12-08.md` D2）：一項是節點加上畫出來的子項目，
 * 與節點是什麼無關（主題樹的卡片、牌組樹的牌組、卡片清單的卡片都用它）。
 *
 * The outline tree: an item is a node plus its drawn children, whatever the node is.
 */

/** 大綱的一項：節點與畫出來的子項目。An outline item. */
export interface OutlineItem<N> {
  readonly node: N
  readonly children: readonly OutlineItem<N>[]
}

/** 攤平後的一列：項目、縮排層級與是否展開。A flattened row. */
export interface OutlineRow<N> {
  item: OutlineItem<N>
  /** 縮排層級（最上層為 0）。The indent level. */
  depth: number
  /** 有子項目而且展開著。Whether its children are shown. */
  open: boolean
}

/**
 * 依展開狀態攤平成列：收起的項目底下的列不算。目前沒有呼叫端，保留給之後的鍵盤上下移動焦點（D3）；
 * 畫面本身是巢狀畫的（展開動畫要有整塊子項目），不用它。
 * Flattens the outline by the open state. No caller yet: kept for keyboard focus movement later (D3); the
 * outline itself is drawn nested.
 * @param items - 大綱的項目。The items.
 * @param open - 展開著的項目 id。The open ids.
 * @param getId - 取項目 id。Gets an item's id.
 * @returns 看得到的列。The visible rows.
 */
export function visibleRows<N>(
  items: readonly OutlineItem<N>[],
  open: ReadonlySet<string>,
  getId: (node: N) => string,
): OutlineRow<N>[] {
  const rows: OutlineRow<N>[] = []
  const walk = (list: readonly OutlineItem<N>[], depth: number) => {
    for (const item of list) {
      const isOpen = item.children.length > 0 && open.has(getId(item.node))
      rows.push({ item, depth, open: isOpen })
      if (isOpen) walk(item.children, depth + 1)
    }
  }
  walk(items, 0)
  return rows
}

/**
 * 所有能展開的項目（有子項目），給「全部展開」用。The ids of every item with children.
 * @param items - 大綱的項目。The items.
 * @param getId - 取項目 id。Gets an item's id.
 * @returns 項目 id。The ids.
 */
export function expandableIds<N>(items: readonly OutlineItem<N>[], getId: (node: N) => string): string[] {
  const ids: string[] = []
  const walk = (list: readonly OutlineItem<N>[]) => {
    for (const item of list) {
      if (item.children.length === 0) continue
      ids.push(getId(item.node))
      walk(item.children)
    }
  }
  walk(items)
  return ids
}
