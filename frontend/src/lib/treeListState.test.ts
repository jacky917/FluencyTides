import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { LIST_OPEN_KEY, MAX_LIST_SCOPES, readListOpen, readListScroll, writeListOpen, writeListScroll } from './treeListState'

/** 記憶體裡的 Storage。An in-memory Storage. */
function memoryStorage(): Storage {
  const data = new Map<string, string>()
  return {
    get length() {
      return data.size
    },
    clear: () => data.clear(),
    getItem: (key) => data.get(key) ?? null,
    key: (index) => [...data.keys()][index] ?? null,
    removeItem: (key) => void data.delete(key),
    setItem: (key, value) => void data.set(key, String(value)),
  }
}

describe('treeListState', () => {
  beforeEach(() => {
    vi.stubGlobal('window', { localStorage: memoryStorage(), sessionStorage: memoryStorage() })
  })
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('remembers the open rows per scope and forgets a scope when everything is closed', () => {
    writeListOpen('a', ['n:1', 'n:2'])
    writeListOpen('b', ['n:3'])
    expect(readListOpen('a')).toEqual(['n:1', 'n:2'])
    expect(readListOpen('b')).toEqual(['n:3'])
    writeListOpen('a', [])
    expect(readListOpen('a')).toEqual([])
    expect(Object.keys(JSON.parse(window.localStorage.getItem(LIST_OPEN_KEY)!))).toEqual(['b'])
  })

  it('keeps only the most recently used scopes', () => {
    for (let i = 0; i <= MAX_LIST_SCOPES; i += 1) writeListOpen(`s${i}`, ['x'])
    expect(readListOpen('s0')).toEqual([])
    expect(readListOpen(`s${MAX_LIST_SCOPES}`)).toEqual(['x'])
  })

  it('moves a scope written again to the newest, so a deck in use is not forgotten', () => {
    for (let i = 0; i < MAX_LIST_SCOPES; i += 1) writeListOpen(`s${i}`, ['x'])
    writeListOpen('s0', ['y'])
    writeListOpen('new', ['z'])
    expect(readListOpen('s0')).toEqual(['y'])
    expect(readListOpen('s1')).toEqual([])
  })

  it('ignores broken stored values', () => {
    window.localStorage.setItem(LIST_OPEN_KEY, '{"a": "x", "b": [1, "n:1"]}')
    expect(readListOpen('a')).toEqual([])
    expect(readListOpen('b')).toEqual(['n:1'])
    window.localStorage.setItem(LIST_OPEN_KEY, 'not json')
    expect(readListOpen('b')).toEqual([])
  })

  it('remembers the scroll position in the session', () => {
    expect(readListScroll('a')).toBe(0)
    writeListScroll('a', 123.6)
    expect(readListScroll('a')).toBe(124)
    window.sessionStorage.setItem('kg-list:b', 'oops')
    expect(readListScroll('b')).toBe(0)
  })
})
