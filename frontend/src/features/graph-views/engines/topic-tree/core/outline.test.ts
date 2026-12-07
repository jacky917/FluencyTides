import { describe, expect, it } from 'vitest'
import { buildOutline, expandableIds, visibleRows } from './outline'
import type { TopicTreeLink, TopicTreeNode } from './types'

const node = (id: string, extra: Partial<TopicTreeNode> = {}): TopicTreeNode => ({ id, label: id, ...extra })
const link = (source: string, target: string): TopicTreeLink => ({ source, target, label: 'child' })

const nodes = ['root', 'a', 'a1', 'a2', 'b', 'orphan'].map((id) => node(id))
const links = [link('root', 'a'), link('a', 'a1'), link('a', 'a2'), link('root', 'b')]

describe('buildOutline', () => {
  it('nests the items in link order and leaves out unreachable nodes', () => {
    const outline = buildOutline(nodes, links)
    expect(outline.root?.id).toBe('root')
    expect(outline.items.map((item) => item.node.id)).toEqual(['a', 'b'])
    expect(outline.items[0].children.map((item) => item.node.id)).toEqual(['a1', 'a2'])
    expect(JSON.stringify(outline)).not.toContain('orphan')
  })

  it('lists each node once even when the data has a cycle', () => {
    const outline = buildOutline(nodes, [...links, link('a1', 'a'), link('a2', 'root')])
    expect(outline.items[0].children.map((item) => item.children.length)).toEqual([0, 0])
  })

  it('is empty without a root', () => {
    expect(buildOutline([node('a')], [])).toEqual({ root: null, items: [] })
  })
})

describe('visibleRows', () => {
  const { items } = buildOutline(nodes, links)

  it('shows only the top level when nothing is open', () => {
    expect(visibleRows(items, new Set()).map((row) => [row.item.node.id, row.depth, row.open])).toEqual([
      ['a', 0, false],
      ['b', 0, false],
    ])
  })

  it('shows the children of open items, indented', () => {
    expect(visibleRows(items, new Set(['a', 'b'])).map((row) => [row.item.node.id, row.depth, row.open])).toEqual([
      ['a', 0, true],
      ['a1', 1, false],
      ['a2', 1, false],
      // b 沒有子項目，開著也不算展開
      ['b', 0, false],
    ])
  })
})

describe('expandableIds', () => {
  it('lists every item with drawn children', () => {
    expect(expandableIds(buildOutline(nodes, links).items)).toEqual(['a'])
  })
})
