/**
 * 清單的排序模式（`docs/wip/person_list_reorder_FEAT_2026-11-30.md`）。
 * The rules of a list's reorder mode.
 *
 * 分段的規則（哪一筆屬於哪一段）在後端，網頁從筆記詳情的 `segments` 讀；這裡只做顯示需要的計算：
 * 把清單分成各段、拖動時算出放下的位置、樂觀更新後的順序，以及 `move_item` 的參數。
 * The backend owns which item belongs to which segment; this module only does the page's arithmetic.
 */

import type { JsonFieldSpec, JsonFieldState } from '../types/api'

/** 清單怎麼調順序；舊的後端沒有宣告時是 `manual`（編輯器的上移、下移）。How a list is reordered. */
export function reorderMode(spec: JsonFieldSpec): 'manual' | 'segmented' | 'fixed' {
  return spec.reorder ?? 'manual'
}

/** 一段：段名與它在原始清單裡的序號（照清單順序）。A segment with the raw indices of its items. */
export interface SegmentGroup {
  name: string
  indices: number[]
}

/**
 * 依卡面的段落把清單分組：`groups` 依 `spec.segments` 的順序（空的段也列），`others` 是不屬於任何一段的（格式不對）。
 * Groups a list by its card-face segments.
 * @param spec - 清單的格式。The list's format.
 * @param state - 清單目前的內容。The list's content.
 * @returns 各段與其他。The segments and the rest.
 */
export function segmentGroups(spec: JsonFieldSpec, state: JsonFieldState): { groups: SegmentGroup[]; others: number[] } {
  const names = spec.segments ?? []
  const segmentOf = (index: number) => state.segments?.[index] ?? null
  const indices = state.items.map((_, index) => index)
  return {
    groups: names.map((name) => ({ name, indices: indices.filter((index) => segmentOf(index) === name) })),
    others: indices.filter((index) => {
      const segment = segmentOf(index)
      return segment === null || !names.includes(segment)
    }),
  }
}

/**
 * 這個清單能不能進排序模式：宣告為 `segmented`、讀得到每一筆的段、能編輯、格式沒壞。
 * Whether the list can enter reorder mode.
 * @param spec - 清單的格式。The list's format.
 * @param state - 清單目前的內容。The list's content.
 * @param editable - 能不能編輯（權限）。Whether editing is allowed.
 * @returns 能時為 true。True when it can.
 */
export function canReorder(spec: JsonFieldSpec, state: JsonFieldState, editable: boolean): boolean {
  return reorderMode(spec) === 'segmented' && editable && state.error === null && Array.isArray(state.segments)
}

/**
 * 那一筆可以調順序嗎：它屬於某一段，而且那一段至少有兩筆。
 * Whether the item can be moved: it belongs to a segment of two or more.
 * @param state - 清單目前的內容。The list's content.
 * @param index - 那一筆。The item.
 * @returns 可以時為 true。True when it can.
 */
export function canMoveItem(state: JsonFieldState, index: number): boolean {
  const segment = state.segments?.[index] ?? null
  return segment !== null && (state.segments ?? []).filter((value) => value === segment).length >= 2
}

/**
 * 清單標題列的「調整順序」從哪一段開始：第一個有兩筆以上的段；沒有這樣的段時為 null。
 * The segment the header's reorder button starts with.
 * @param groups - 各段。The segments.
 * @returns 段名或 null。The segment name, or null.
 */
export function firstSortableSegment(groups: SegmentGroup[]): string | null {
  return groups.find((group) => group.indices.length >= 2)?.name ?? null
}

/**
 * 拖動時放下的位置：拖動的那一列中心以上的其他列有幾列（各列中心是開始拖時量的，同高時剛好是正確的位置）。
 * Where the dragged row would land: the number of other rows whose center is above the dragged row's center.
 * @param centers - 開始拖時每一列的中心（段內順序）。Each row's center when the drag began.
 * @param from - 拖動的那一列。The dragged row.
 * @param center - 拖動的那一列現在的中心。The dragged row's center now.
 * @returns 段內位置（0 起算）。The position within the segment.
 */
export function dropPosition(centers: number[], from: number, center: number): number {
  return centers.filter((value, index) => index !== from && value < center).length
}

/**
 * 拖動時其他列要讓開多少：拖的那一列往下拖過的列往上移一格，往上拖過的列往下移一格，其他不動。
 * How far another row shifts while a row is dragged from `from` to `over`.
 * @param position - 那一列（段內位置）。The row.
 * @param from - 拖的那一列。The dragged row.
 * @param over - 放下的位置。Where it would land.
 * @param pitch - 一格的高度（拖的那一列的高度加間距）。One row's height plus the gap.
 * @returns 位移（像素，正的往下）。The shift in pixels, positive downward.
 */
export function rowShift(position: number, from: number, over: number, pitch: number): number {
  if (from < over && position > from && position <= over) return -pitch
  if (from > over && position >= over && position < from) return pitch
  return 0
}

/**
 * 每一列的 React 鍵：指紋加上第幾個同指紋的（同內容的兩筆指紋相同）。用序號當鍵的話，移動後新的順序一到，
 * 同一個 DOM 元素會換成另一筆（焦點、動畫都跟著跑掉）。
 * Stable row keys: the fingerprint plus its occurrence.
 * @param fingerprints - 每一筆的指紋。Each item's fingerprint.
 * @returns 和 `fingerprints` 一一對應的鍵。One key per item.
 */
export function rowKeys(fingerprints: readonly string[]): string[] {
  const seen = new Map<string, number>()
  return fingerprints.map((fingerprint) => {
    const count = seen.get(fingerprint) ?? 0
    seen.set(fingerprint, count + 1)
    return `${fingerprint}#${count}`
  })
}

/**
 * 移動後的新順序：第 `from` 個放到位置 `to`（不改原陣列）。
 * The order after moving `from` to `to`.
 * @param order - 原本的順序。The order.
 * @param from - 移動的那一個。The one moved.
 * @param to - 移動後的位置。Its position after the move.
 * @returns 新的順序。The new order.
 */
export function movePreview<T>(order: readonly T[], from: number, to: number): T[] {
  const next = [...order]
  const [moved] = next.splice(from, 1)
  next.splice(to, 0, moved)
  return next
}

/**
 * `move_item` 的參數：把那一筆移到它那一段的第 `to` 個位置（0 起算，計畫書 D1）。帶上看到它時的段：
 * 那一筆在別處被劃掉、標成完成時指紋不變，後端靠段名發現它已經換段（回 409）。
 * The parameters of `move_item`.
 * @param field - 清單。The list.
 * @param index - 那一筆目前的序號。The item's index.
 * @param fingerprint - 那一筆的指紋。The item's fingerprint.
 * @param segment - 看到它時它所在的段。The segment it was seen in.
 * @param to - 移動後在段內的位置。The position within the segment after the move.
 * @returns 參數。The parameters.
 */
export function moveItemParams(
  field: string,
  index: number,
  fingerprint: string,
  segment: string,
  to: number,
): Record<string, unknown> {
  return { field, index, fingerprint, segment, to }
}
