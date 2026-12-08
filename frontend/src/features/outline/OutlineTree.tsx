/**
 * 大綱的基底（`docs/wip/outline_shared_component_FEAT_2026-12-08.md` D2、D3）：把樹巢狀畫出來，子項目放在共用的
 * 展開區塊（{@link OutlineExpand}）裡。每一項的列怎麼畫、點了做什麼、展開狀態存哪裡，都由用它的地方決定
 * （主題大綱、牌組樹、卡片清單各自的「子類」）。
 *
 * The outline base: draws the tree nested, with children in the shared expand region. Rows, actions and the
 * open state belong to each user of the base.
 */

import type { CSSProperties, HTMLAttributes, LiHTMLAttributes, ReactNode } from 'react'
import { ChevronRight } from 'lucide-react'
import { OutlineExpand } from './OutlineExpand'
import type { OutlineMotion } from './style'
import type { OutlineItem } from './tree'
import { useMotionDuration } from './useReducedMotion'

/** 畫一項時的狀態。The state of an item being drawn. */
export interface OutlineItemState {
  /** 縮排層級（最上層為 0）。The indent level. */
  depth: number
  /** 有子項目。Whether it has children. */
  hasChildren: boolean
  /** 有子項目而且展開著。Whether its children are shown. */
  open: boolean
}

/** {@link OutlineTree} 的 props。Props of {@link OutlineTree}. */
export interface OutlineTreeProps<N> {
  items: readonly OutlineItem<N>[]
  /** 取項目 id（React 的 key、展開狀態的鍵），整棵樹內不可重複。Gets an item's id, unique in the tree. */
  getId: (node: N) => string
  /** 某一項是否展開。Whether an item is open. */
  isOpen: (id: string) => boolean
  /** 展開與收起的動畫。The motion. */
  motion: OutlineMotion
  /** 畫一項的列（子項目以外的部分）。Draws an item's row, everything but its children. */
  renderItem: (item: OutlineItem<N>, state: OutlineItemState) => ReactNode
  /** 每一項 `<li>` 的屬性（role、aria、class）。The attributes of an item's `<li>`. */
  itemProps?: (item: OutlineItem<N>, state: OutlineItemState) => LiHTMLAttributes<HTMLLIElement>
  /** 最上層 `<ul>` 的屬性。The top-level list's attributes. */
  listProps?: HTMLAttributes<HTMLUListElement> & { [data: `data-${string}`]: string | boolean | undefined }
  /** 放在最上層最前面的 `<li>`（例如牌組樹的「全部牌組」）。Items placed before the tree's own. */
  leading?: ReactNode
  /** 子項目 `<ul>` 的 class（例如和上一列的間距）。The class of a nested list. */
  groupClassName?: string
  /** 子項目 `<ul>` 的 style。The style of a nested list. */
  groupStyle?: CSSProperties
  /** 子項目 `<ul>` 的 role（樹狀時為 `group`）。The role of a nested list. */
  groupRole?: string
}

/**
 * 巢狀畫出大綱。Draws the outline nested.
 * @param props - 見 {@link OutlineTreeProps}。See {@link OutlineTreeProps}.
 * @returns 清單 JSX。The list JSX.
 */
export function OutlineTree<N>({
  items,
  getId,
  isOpen,
  motion,
  renderItem,
  itemProps,
  listProps,
  leading,
  groupClassName,
  groupStyle,
  groupRole,
}: OutlineTreeProps<N>) {
  const renderList = (list: readonly OutlineItem<N>[], depth: number): ReactNode =>
    list.map((item) => {
      const id = getId(item.node)
      const hasChildren = item.children.length > 0
      const state: OutlineItemState = { depth, hasChildren, open: hasChildren && isOpen(id) }
      return (
        <li key={id} {...itemProps?.(item, state)}>
          {renderItem(item, state)}
          {hasChildren && (
            <OutlineExpand open={state.open} motion={motion}>
              <ul role={groupRole} className={groupClassName} style={groupStyle}>
                {renderList(item.children, depth + 1)}
              </ul>
            </OutlineExpand>
          )}
        </li>
      )
    })
  return (
    <ul {...listProps}>
      {leading}
      {renderList(items, 0)}
    </ul>
  )
}

/** {@link OutlineChevron} 的 props。Props of {@link OutlineChevron}. */
export interface OutlineChevronProps {
  open: boolean
  motion: OutlineMotion
  className?: string
}

/**
 * 展開鈕的箭頭：展開時轉 90 度，速度與展開區塊相同（減少動態效果時不轉動畫）。The expand chevron, turning with the region's motion.
 * @param props - 見 {@link OutlineChevronProps}。See {@link OutlineChevronProps}.
 * @returns 圖示 JSX。The icon JSX.
 */
export function OutlineChevron({ open, motion, className }: OutlineChevronProps) {
  const duration = useMotionDuration(motion)
  return (
    <ChevronRight
      className={className}
      style={{
        transform: open ? 'rotate(90deg)' : undefined,
        transition: duration > 0 ? `transform ${duration}ms ${motion.easing}` : undefined,
      }}
      aria-hidden
    />
  )
}
