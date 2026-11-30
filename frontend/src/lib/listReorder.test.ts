import { describe, expect, it } from 'vitest'
import {
  canMoveItem,
  canReorder,
  dropPosition,
  firstSortableSegment,
  movePreview,
  reorderMode,
  rowKeys,
  rowShift,
  segmentGroups,
} from './listReorder'
import type { JsonFieldSpec, JsonFieldState } from '../types/api'

const spec: JsonFieldSpec = { title: '興趣', item_schema: {}, reorder: 'segmented', segments: ['有效', '已劃掉'], time_keys: ['since'] }
const state = (segments: (string | null)[] | null | undefined): JsonFieldState => ({
  items: (segments ?? []).map((_, i) => ({ value: `v${i}` })),
  fingerprints: (segments ?? []).map((_, i) => `fp${i}`),
  version: 'v',
  error: null,
  segments,
})

describe('segmentGroups', () => {
  it('groups by the card-face segments in order, malformed items apart', () => {
    const result = segmentGroups(spec, state(['已劃掉', '有效', null, '有效']))
    expect(result.groups).toEqual([
      { name: '有效', indices: [1, 3] },
      { name: '已劃掉', indices: [0] },
    ])
    expect(result.others).toEqual([2])
  })

  it('puts items of an undeclared segment with the rest', () => {
    expect(segmentGroups(spec, state(['有效', '現職'])).others).toEqual([1])
  })

  it('lists empty segments too', () => {
    expect(segmentGroups(spec, state(['有效'])).groups[1]).toEqual({ name: '已劃掉', indices: [] })
  })
})

describe('canReorder / canMoveItem', () => {
  it('needs a segmented list with segments, editable and readable', () => {
    expect(canReorder(spec, state(['有效']), true)).toBe(true)
    expect(canReorder(spec, state(['有效']), false)).toBe(false)
    expect(canReorder(spec, state(null), true)).toBe(false)
    expect(canReorder({ ...spec, reorder: 'fixed' }, state(['有效']), true)).toBe(false)
    expect(canReorder(spec, { ...state(['有效']), error: '壞了' }, true)).toBe(false)
  })

  it('an item moves only in a segment of two or more', () => {
    const s = state(['有效', '已劃掉', '有效', null])
    expect(canMoveItem(s, 0)).toBe(true)
    expect(canMoveItem(s, 1)).toBe(false)
    expect(canMoveItem(s, 3)).toBe(false)
  })

  it('old backends without the key are manual', () => {
    expect(reorderMode({ title: 'x', item_schema: {} })).toBe('manual')
  })
})

describe('firstSortableSegment', () => {
  it('is the first segment with two or more items', () => {
    expect(firstSortableSegment([{ name: 'a', indices: [0] }, { name: 'b', indices: [1, 2] }])).toBe('b')
    expect(firstSortableSegment([{ name: 'a', indices: [0] }])).toBeNull()
  })
})

describe('dropPosition', () => {
  const centers = [20, 60, 100, 140]
  it('stays put without moving', () => {
    expect(dropPosition(centers, 1, 60)).toBe(1)
  })
  it('passes the rows whose center it crosses', () => {
    expect(dropPosition(centers, 0, 61)).toBe(1)
    expect(dropPosition(centers, 0, 200)).toBe(3)
    expect(dropPosition(centers, 3, 59)).toBe(1)
    expect(dropPosition(centers, 3, -50)).toBe(0)
  })
})

describe('movePreview', () => {
  it('moves without changing the input', () => {
    const order = [10, 11, 12, 13]
    expect(movePreview(order, 3, 0)).toEqual([13, 10, 11, 12])
    expect(movePreview(order, 0, 2)).toEqual([11, 12, 10, 13])
    expect(order).toEqual([10, 11, 12, 13])
  })
})

describe('rowShift', () => {
  it('moves the rows passed over by one row, the others stay', () => {
    // 第 0 列拖到第 2 列：第 1、2 列往上讓
    expect([0, 1, 2, 3].map((p) => rowShift(p, 0, 2, 40))).toEqual([0, -40, -40, 0])
    // 第 3 列拖到第 1 列：第 1、2 列往下讓
    expect([0, 1, 2, 3].map((p) => rowShift(p, 3, 1, 40))).toEqual([0, 40, 40, 0])
    expect([0, 1, 2].map((p) => rowShift(p, 1, 1, 40))).toEqual([0, 0, 0])
  })
})

describe('rowKeys', () => {
  it('tells apart items with the same fingerprint', () => {
    expect(rowKeys(['a', 'b', 'a'])).toEqual(['a#0', 'b#0', 'a#1'])
  })
  it('keeps each item\'s key when the order changes', () => {
    expect(rowKeys(['b', 'a'])).toEqual(['b#0', 'a#0'])
  })
})
