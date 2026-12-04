/**
 * 一項變更是新增、刪除還是修改（`components/shared/DiffCard.tsx` 用）。
 * Whether a change is an addition, a removal or a modification.
 */

import type { ReactNode } from 'react'

/** 變更的種類。The kind of change. */
export type DiffChange = 'add' | 'remove' | 'modify'

/** 有沒有內容（React 不畫的 null、undefined、false 都算沒有）。Whether a side has content. */
function present(side: ReactNode): boolean {
  return side !== undefined && side !== null && side !== false
}

/**
 * 依兩邊有沒有內容決定是哪一種變更。Which kind of change the two sides make.
 * @param removed - − 那一條的內容（改之前、要刪的）。The removed side.
 * @param added - + 那一條的內容（改之後、要加的）。The added side.
 * @returns 變更種類；兩邊都沒有時為 null。The kind, or null when both sides are empty.
 */
export function diffChange(removed: ReactNode, added: ReactNode): DiffChange | null {
  if (present(removed) && present(added)) return 'modify'
  if (present(removed)) return 'remove'
  if (present(added)) return 'add'
  return null
}
