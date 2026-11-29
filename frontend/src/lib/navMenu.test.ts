import { describe, expect, it } from 'vitest'
import { sanitizeHiddenNav, visibleNavItems } from './navMenu'

describe('sanitizeHiddenNav', () => {
  it('只留可以隱藏的路徑並去掉重複', () => {
    expect(sanitizeHiddenNav(['/story', '/cards', '/story', '/', '/preferences', 3, null])).toEqual(['/story', '/cards'])
  })
  it('格式壞掉時當作都不隱藏', () => {
    expect(sanitizeHiddenNav(null)).toEqual([])
    expect(sanitizeHiddenNav('/cards')).toEqual([])
    expect(sanitizeHiddenNav({ '/cards': true })).toEqual([])
  })
})

describe('visibleNavItems', () => {
  const items = [{ path: '/' }, { path: '/cards' }, { path: '/graph' }, { path: '/story' }, { path: '/preferences' }]
  it('去掉被隱藏的、順序不變', () => {
    expect(visibleNavItems(items, ['/story', '/cards']).map((i) => i.path)).toEqual(['/', '/graph', '/preferences'])
  })
  it('沒有隱藏時全部顯示', () => {
    expect(visibleNavItems(items, [])).toHaveLength(5)
  })
})
