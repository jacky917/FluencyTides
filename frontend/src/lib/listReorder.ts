/**
 * 清單的排序模式（`docs/wip/person_list_reorder_FEAT_2026-11-30.md`）。
 * The rules of a list's reorder mode.
 *
 * 分段的規則（哪一筆屬於哪一段）在後端，網頁從筆記詳情的 `segments` 讀；這裡只做顯示需要的計算。
 * The backend owns which item belongs to which segment; this module only does the page's arithmetic.
 */

/**
 * `move_item` 的參數：把那一筆移到它那一段的第 `to` 個位置（0 起算，計畫書 D1）。
 * The parameters of `move_item`.
 * @param field - 清單。The list.
 * @param index - 那一筆目前的序號。The item's index.
 * @param fingerprint - 那一筆的指紋。The item's fingerprint.
 * @param to - 移動後在段內的位置。The position within the segment after the move.
 * @returns 參數。The parameters.
 */
export function moveItemParams(field: string, index: number, fingerprint: string, to: number): Record<string, unknown> {
  return { field, index, fingerprint, to }
}
