import { describe, expect, it } from 'vitest'
import type { TopicTreeLink, TopicTreeNode } from './types'
import {
  BADGE_HIT_WIDTH,
  badgeText,
  LEVEL_GAP,
  NARROW_SPACING,
  WIDE_SPACING,
  ROW_GAP,
  deckCrumbs,
  enterDeck,
  isFolded,
  isNarrowWidth,
  isOnBadge,
  layoutTree,
  nodeAt,
  tapAction,
  treeCamera,
} from './layout'

const node = (id: string, extra: Partial<TopicTreeNode> = {}): TopicTreeNode => ({ id, label: id, ...extra })
const link = (source: string, target: string): TopicTreeLink => ({ source, target, label: 'child' })

describe('layoutTree', () => {
  it('puts levels in columns, leaves in rows and parents between their children', () => {
    const nodes = ['root', 'a', 'a1', 'a2', 'b'].map((id) => node(id))
    const links = [link('root', 'a'), link('a', 'a1'), link('a', 'a2'), link('root', 'b')]
    const pos = layoutTree(nodes, links)

    expect(pos.get('a1')).toEqual({ x: 2 * LEVEL_GAP, y: 0 })
    expect(pos.get('a2')).toEqual({ x: 2 * LEVEL_GAP, y: ROW_GAP })
    expect(pos.get('a')).toEqual({ x: LEVEL_GAP, y: ROW_GAP / 2 })
    expect(pos.get('b')).toEqual({ x: LEVEL_GAP, y: 2 * ROW_GAP })
    expect(pos.get('root')).toEqual({ x: 0, y: (ROW_GAP / 2 + 2 * ROW_GAP) / 2 })
  })

  it('accepts links whose ends force-graph already replaced with node objects', () => {
    const nodes = [node('root'), node('a')]
    const links = [{ source: { id: 'root' }, target: { id: 'a' } } as unknown as TopicTreeLink]
    expect(layoutTree(nodes, links).get('a')).toEqual({ x: LEVEL_GAP, y: 0 })
  })

  it('skips unreachable nodes, unknown ends and cycles', () => {
    const nodes = [node('root'), node('a'), node('lonely')]
    const links = [link('root', 'a'), link('a', 'root'), link('a', 'ghost')]
    const pos = layoutTree(nodes, links)
    expect([...pos.keys()].sort()).toEqual(['a', 'root'])
  })

  it('returns nothing without a root', () => {
    expect(layoutTree([node('a')], []).size).toBe(0)
  })
})

describe('isFolded', () => {
  it('is true only when the node has children and none is drawn', () => {
    const links = [link('root', 'a')]
    expect(isFolded(node('a', { child_count: 2 }), links)).toBe(true)
    expect(isFolded(node('root', { child_count: 1 }), links)).toBe(false)
    expect(isFolded(node('b', { child_count: 0 }), links)).toBe(false)
  })
})

describe('tapAction', () => {
  const parent = node('a', { kind: 'card', child_deck: 'D::a', child_count: 3, note_id: 1 })

  it('opens the card page on the box and enters on the badge', () => {
    expect(tapAction(parent, false)).toEqual({ card: 1 })
    expect(tapAction(parent, true)).toEqual({ enter: 'D::a' })
  })

  it('opens a card without children wherever it is tapped', () => {
    const leaf = node('b', { kind: 'card', child_deck: null, child_count: 0, note_id: 2 })
    expect(tapAction(leaf, false)).toEqual({ card: 2 })
    expect(tapAction(leaf, true)).toEqual({ card: 2 })
  })

  it('enters a category deck anywhere, since it has no card', () => {
    const deck = node('d', { kind: 'deck', child_deck: 'D::x', child_count: 1 })
    expect(tapAction(deck, false)).toEqual({ enter: 'D::x' })
    expect(tapAction(node('e', { kind: 'deck', child_deck: null, child_count: 0 }), false)).toBeNull()
  })

  it('shows the badge only on nodes that can be entered', () => {
    expect(badgeText(parent)).toBe('3 ›')
    expect(badgeText(node('b', { kind: 'card', child_deck: null, child_count: 0, note_id: 2 }))).toBe('')
    expect(badgeText(node('root', { kind: 'root', child_deck: 'D', child_count: 3 }))).toBe('')
  })

  it('never enters the root: a topic card root opens its card page', () => {
    expect(tapAction(node('root', { kind: 'root', child_deck: 'D', child_count: 3, note_id: 9 }), true)).toEqual({ card: 9 })
    expect(tapAction(node('root', { kind: 'root', child_deck: 'D', child_count: 3 }), true)).toBeNull()
    expect(enterDeck(node('root', { kind: 'root', child_deck: 'D', child_count: 3 }))).toBeNull()
  })
})

describe('nodeAt and isOnBadge', () => {
  const box = { nodeWidth: 100, nodeHeight: 20 }
  const nodes = [{ id: 'a', x: 0, y: 0 }, { id: 'b', x: 0, y: 50 }]

  it('finds the box under a point', () => {
    expect(nodeAt(nodes, { x: 49, y: 9 }, box)?.id).toBe('a')
    expect(nodeAt(nodes, { x: 0, y: 45 }, box)?.id).toBe('b')
    expect(nodeAt(nodes, { x: 0, y: 25 }, box)).toBeNull()
  })

  it('treats the right edge of the box as the badge', () => {
    expect(isOnBadge(nodes[0], { x: 50 - BADGE_HIT_WIDTH, y: 0 }, box)).toBe(true)
    expect(isOnBadge(nodes[0], { x: 50 - BADGE_HIT_WIDTH - 1, y: 0 }, box)).toBe(false)
  })
})

describe('deckCrumbs', () => {
  it('lists every level of the path, starting from all decks', () => {
    expect(deckCrumbs('日常會話::日本語面接')).toEqual([
      { label: '全部牌組', deck: null },
      { label: '日常會話', deck: '日常會話' },
      { label: '日本語面接', deck: '日常會話::日本語面接' },
    ])
    expect(deckCrumbs(null)).toEqual([{ label: '全部牌組', deck: null }])
  })
})

describe('layoutTree with narrow spacing', () => {
  it('uses the given column and row gaps', () => {
    const nodes = ['root', 'a', 'b'].map((id) => node(id))
    const pos = layoutTree(nodes, [link('root', 'a'), link('root', 'b')], 'root', NARROW_SPACING)
    expect(pos.get('a')).toEqual({ x: NARROW_SPACING.levelGap, y: 0 })
    expect(pos.get('b')).toEqual({ x: NARROW_SPACING.levelGap, y: NARROW_SPACING.rowGap })
  })
})

describe('treeCamera', () => {
  const box = { nodeWidth: 100, nodeHeight: 20 }

  it('returns null without nodes or size', () => {
    expect(treeCamera([], box, 300, 300, 'fit')).toBeNull()
    expect(treeCamera([{ x: 0, y: 0 }], box, 0, 300, 'fit')).toBeNull()
  })

  it('never returns a zero or negative zoom on a canvas smaller than the margin', () => {
    const cam = treeCamera([{ x: 0, y: 0 }, { x: 1000, y: 0 }], box, 40, 40, 'fit')!
    expect(cam.zoom).toBeGreaterThan(0)
  })

  it('fits the whole tree, centred, at most 1.5x', () => {
    // 寬 1100（-50…1050）、高 20：寬度決定縮放 (1000-64)/1100
    const cam = treeCamera([{ x: 0, y: 0 }, { x: 1000, y: 0 }], box, 1000, 600, 'fit')!
    expect(cam.zoom).toBeCloseTo(936 / 1100)
    expect(cam).toMatchObject({ x: 500, y: 0 })
    expect(treeCamera([{ x: 0, y: 0 }], box, 1000, 600, 'fit')!.zoom).toBe(1.5)
  })

  it('reads at 100% from the top-left when the tree does not fit', () => {
    // 樹 -50…450 × -10…290，畫布 300×200：兩個方向都放不下
    const cam = treeCamera([{ x: 0, y: 0 }, { x: 400, y: 280 }], box, 300, 200, 'readable')!
    expect(cam).toEqual({ zoom: 1, x: -50 + 150 - 12, y: -10 + 100 - 12 })
  })

  it('centres the direction that fits at 100%', () => {
    // 樹高 20 放得下、寬 500 放不下
    const cam = treeCamera([{ x: 0, y: 0 }, { x: 400, y: 0 }], box, 300, 200, 'readable')!
    expect(cam).toEqual({ zoom: 1, x: -50 + 150 - 12, y: 0 })
  })

  it('is the fit framing when the whole tree fits at 100% or more', () => {
    const points = [{ x: 0, y: 0 }, { x: 100, y: 0 }]
    expect(treeCamera(points, box, 375, 600, 'readable')).toEqual(treeCamera(points, box, 375, 600, 'fit'))
  })
})

describe('spacing', () => {
  it('keeps boxes apart and leaves room left of the badge in both layouts', () => {
    for (const spacing of [WIDE_SPACING, NARROW_SPACING]) {
      expect(spacing.nodeWidth).toBeLessThan(spacing.levelGap)
      expect(spacing.nodeHeight).toBeLessThan(spacing.rowGap)
      expect(BADGE_HIT_WIDTH).toBeLessThan(spacing.nodeWidth / 2)
    }
  })

  it('uses the narrow layout only on measured narrow canvases', () => {
    expect(isNarrowWidth(375)).toBe(true)
    expect(isNarrowWidth(800)).toBe(false)
    expect(isNarrowWidth(0)).toBe(false)
    expect(isNarrowWidth(undefined)).toBe(false)
  })
})
