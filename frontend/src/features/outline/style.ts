/**
 * 大綱的樣式值（`docs/wip/outline_shared_component_FEAT_2026-12-08.md` D2）：每個用到大綱的地方（主題大綱、
 * 牌組樹、卡片清單）有自己的樣式型別與預設值（＝它現在的樣子），共用的只有動畫。子樣式用
 * {@link defineStyle} 只寫和基底不同的欄位。
 *
 * Outline style values: each user of the outline has its own style type and default; sub-styles override
 * only what differs, via {@link defineStyle}.
 */

/** 展開與收起的動畫。The expand and collapse motion. */
export interface OutlineMotion {
  /** 動畫長度（毫秒）；0 為不動畫。The duration in ms; 0 means none. */
  durationMs: number
  /** CSS 的 timing function。The CSS easing. */
  easing: string
}

/**
 * 預設的動畫：和網站其他收合區塊一樣（tw-animate-css 的 collapsible-down／up：0.2 秒、ease-out）。
 * The default motion, matching the site's other collapsible regions.
 */
export const DEFAULT_MOTION: Readonly<OutlineMotion> = Object.freeze({ durationMs: 200, easing: 'ease-out' })

/** 每一層都可以省略的部分覆寫。A recursive partial override. */
export type StyleOverride<T> = {
  [K in keyof T]?: T[K] extends readonly unknown[] ? T[K] : T[K] extends object ? StyleOverride<T[K]> : T[K]
}

/** 是不是要往下合併的物件（陣列、函式整個換掉）。Whether a value is a plain object to merge into. */
function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/**
 * 由基底與覆寫做出新樣式：物件逐層合併，其餘（數字、字串、陣列、函式）直接換掉；`undefined` 的欄位沿用基底。
 * 不改動基底，結果是新的凍結物件，可以再當別的樣式的基底。
 * Builds a style from a base and an override, merging objects level by level; the result is frozen.
 * @param base - 基底樣式。The base style.
 * @param override - 只寫要改的欄位。Only the fields that change.
 * @returns 新樣式。The new style.
 */
export function defineStyle<T extends object>(base: T, override: StyleOverride<T>): Readonly<T> {
  const merge = (left: unknown, right: unknown): unknown => {
    if (right === undefined) return left
    if (!isPlainObject(left) || !isPlainObject(right)) return right
    const out: Record<string, unknown> = { ...left }
    for (const [key, value] of Object.entries(right)) out[key] = merge(left[key], value)
    return Object.freeze(out)
  }
  return merge(base, override) as Readonly<T>
}
