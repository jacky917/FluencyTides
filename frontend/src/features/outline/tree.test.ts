import { describe, expect, it } from 'vitest'
import { expandableIds, visibleRows, type OutlineItem } from './tree'

const item = (id: string, children: OutlineItem<string>[] = []): OutlineItem<string> => ({ node: id, children })
const id = (node: string) => node

// a（a1、a2）、b
const items = [item('a', [item('a1'), item('a2')]), item('b')]

describe('visibleRows', () => {
  it('shows only the top level when nothing is open', () => {
    expect(visibleRows(items, new Set(), id).map((row) => [row.item.node, row.depth, row.open])).toEqual([
      ['a', 0, false],
      ['b', 0, false],
    ])
  })

  it('shows the children of open items, indented', () => {
    expect(visibleRows(items, new Set(['a', 'b']), id).map((row) => [row.item.node, row.depth, row.open])).toEqual([
      ['a', 0, true],
      ['a1', 1, false],
      ['a2', 1, false],
      // b 沒有子項目，開著也不算展開
      ['b', 0, false],
    ])
  })
})

describe('expandableIds', () => {
  it('lists every item with children, nested ones included', () => {
    expect(expandableIds([item('x', [item('y', [item('z')])]), ...items], id)).toEqual(['x', 'y', 'a'])
  })
})
