import { describe, expect, it } from 'vitest'
import type { DashboardCardStates, DashboardResponse } from '../types/api'
import {
  BAR_GAP,
  MIN_BAR_HEIGHT,
  barLayout,
  cardsLink,
  clockTime,
  failedParts,
  monthDay,
  relativeTime,
  shortSha,
  stateSegments,
  topRoundedBarPath,
} from './dashboard'
import { isDashboardEntry, parseBrowseParams, searchToRemember } from './cardBrowse'

describe('cardsLink', () => {
  it('round-trips a search with quotes, spaces and operators through the card page parser', () => {
    const query = 'is:review -is:learn prop:ivl>=21 -is:suspended'
    const link = cardsLink({ query })
    const parsed = parseBrowseParams(new URLSearchParams(link.split('?')[1]))
    expect(parsed.search).toBe(query)
    expect(parsed.deck).toBeNull()
  })

  it('keeps escaped note type searches intact', () => {
    const query = '(note:"Expression\\_Master\\_Dark")'
    expect(parseBrowseParams(new URLSearchParams(cardsLink({ query }).split('?')[1])).search).toBe(query)
  })

  it('links a deck', () => {
    expect(parseBrowseParams(new URLSearchParams(cardsLink({ deck: '日本語' }).split('?')[1])).deck).toBe('日本語')
  })

  it('marks every link as coming from the dashboard, even the whole collection', () => {
    const whole = new URLSearchParams(cardsLink({}).split('?')[1])
    // 網址不是空的：卡片頁不會跳回上次的位置；標記也不會被記成瀏覽位置
    // Not empty, so the card page does not restore the last position; the marker is not remembered
    expect(whole.toString()).not.toBe('')
    expect(isDashboardEntry(whole)).toBe(true)
    expect(isDashboardEntry(new URLSearchParams(cardsLink({ query: 'tag:leech' }).split('?')[1]))).toBe(true)
    expect(searchToRemember(whole)).toBe('')
  })
})

describe('isDashboardEntry', () => {
  it('needs the exact marker', () => {
    expect(isDashboardEntry(new URLSearchParams('from=dashboard'))).toBe(true)
    expect(isDashboardEntry(new URLSearchParams('from=elsewhere'))).toBe(false)
    expect(isDashboardEntry(new URLSearchParams('q=x'))).toBe(false)
  })
})

describe('shortSha', () => {
  it('shortens a sha and hides local runs', () => {
    expect(shortSha('0123abcdef9876')).toBe('0123abc')
    expect(shortSha('unknown')).toBeNull()
    expect(shortSha('')).toBeNull()
  })
})

describe('relativeTime', () => {
  const now = new Date('2026-11-28T12:00:00+09:00')
  it.each([
    ['2026-11-28T11:59:30+09:00', '剛剛'],
    ['2026-11-28T12:05:00+09:00', '剛剛'],
    ['2026-11-28T11:57:00+09:00', '3 分鐘前'],
    ['2026-11-28T09:00:00+09:00', '3 小時前'],
    ['2026-11-26T12:00:00+09:00', '2 天前'],
  ])('%s → %s', (iso, expected) => {
    expect(relativeTime(iso, now)).toBe(expected)
  })

  it('returns an unparseable value unchanged', () => {
    expect(relativeTime('later', now)).toBe('later')
  })
})

describe('clockTime and monthDay', () => {
  it('formats hours and minutes in the local time zone', () => {
    const local = new Date(2026, 10, 28, 9, 5)
    expect(clockTime(local.toISOString())).toBe('09:05')
  })

  it('formats a day without padding', () => {
    expect(monthDay('2026-01-07')).toBe('1/7')
    expect(monthDay('bad')).toBe('bad')
  })
})

describe('stateSegments', () => {
  const count = (n: number, query = `q${n}`) => ({ count: n, query })
  const states: DashboardCardStates = {
    new: count(10), learn: count(5), young: count(20), mature: count(60), suspended: count(5), other: 0,
  }

  it('keeps the fixed order and colour regardless of the counts', () => {
    const segments = stateSegments(states, 100)
    expect(segments.map((s) => s.key)).toEqual(['new', 'learn', 'young', 'mature', 'suspended'])
    expect(segments.map((s) => s.swatch)).toEqual([
      'bg-state-new', 'bg-state-learn', 'bg-state-young', 'bg-state-mature', 'bg-state-suspended',
    ])
    expect(segments[3]).toMatchObject({ count: 60, share: 0.6, query: 'q60' })
  })

  it('gives zero shares for an empty collection', () => {
    expect(stateSegments(states, 0).every((s) => s.share === 0)).toBe(true)
  })
})

describe('barLayout', () => {
  const days = [
    { date: '2026-11-26', count: 0 },
    { date: '2026-11-27', count: 100 },
    { date: '2026-11-28', count: 1 },
  ]

  it('scales to the tallest bar, keeps tiny counts visible, and marks today', () => {
    const { bars, max } = barLayout(days, 300, 100)
    expect(max).toBe(100)
    expect(bars.map((b) => b.height)).toEqual([0, 100, MIN_BAR_HEIGHT])
    expect(bars.map((b) => b.y)).toEqual([100, 0, 100 - MIN_BAR_HEIGHT])
    expect(bars.map((b) => b.isToday)).toEqual([false, false, true])
  })

  it('leaves a gap between bars and fills the width with columns', () => {
    const { bars } = barLayout(days, 300, 100)
    expect(bars[0].width).toBe(100 - BAR_GAP)
    expect(bars[1].x - (bars[0].x + bars[0].width)).toBeCloseTo(BAR_GAP)
    expect(bars[2].columnX + bars[2].columnWidth).toBe(300)
  })

  it('has no bars before the width is known, and none taller than zero with no reviews', () => {
    expect(barLayout(days, 0, 100).bars).toEqual([])
    const empty = barLayout(days.map((d) => ({ ...d, count: 0 })), 300, 100)
    expect(empty.max).toBe(0)
    expect(empty.bars.every((b) => b.height === 0)).toBe(true)
  })
})

describe('topRoundedBarPath', () => {
  it('rounds only the top and clamps the radius to the bar', () => {
    expect(topRoundedBarPath({ x: 0, y: 10, width: 10, height: 90 })).toBe(
      'M0,100 V14 Q0,10 4,10 H6 Q10,10 10,14 V100 Z',
    )
    expect(topRoundedBarPath({ x: 0, y: 98, width: 10, height: 2 })).toContain('Q0,98 2,98')
  })

  it('draws nothing for a zero-height bar', () => {
    expect(topRoundedBarPath({ x: 0, y: 100, width: 10, height: 0 })).toBe('')
  })
})

describe('failedParts', () => {
  const ok = <T,>(data: T) => ({ ok: true as const, data, error: null })
  const down = { ok: false as const, data: null, error: { code: 'ANKI_UNREACHABLE' as const, message: 'down' } }
  const healthy = (): DashboardResponse => ({
    generated_at: '2026-11-29T09:00:00+09:00',
    today: ok({} as never),
    counts: ok({} as never),
    reviews: ok({} as never),
    system: {
      git_sha: 'abc',
      anki: { reachable: true, version: 6, latency_ms: 100, error: null },
      last_sync: { at: '2026-11-29T08:00:00+09:00', ok: true, error: null },
      database: { reachable: true, error: null },
      models: [],
      models_db_ok: true,
      models_error: null,
    },
    pending: { draft: null, draft_error: null, leeches: ok({ count: 0, query: 'tag:leech' }) },
  })

  it('is empty when everything answered, including before the first sync', () => {
    expect(failedParts(healthy())).toEqual([])
    expect(failedParts({ ...healthy(), system: { ...healthy().system, last_sync: null } })).toEqual([])
  })

  it('lists every failed part in page order', () => {
    const data = healthy()
    const broken: DashboardResponse = {
      ...data,
      today: down,
      counts: down,
      reviews: down,
      pending: { ...data.pending, draft_error: 'x', leeches: down },
      system: {
        ...data.system,
        anki: { reachable: false, version: null, latency_ms: null, error: 'down' },
        last_sync: { at: data.generated_at, ok: false, error: 'x' },
        database: { reachable: false, error: 'x' },
        models_error: 'x',
      },
    }
    expect(failedParts(broken)).toEqual([
      '今日', '複習趨勢', '卡片數量', '頑固卡', '建卡草稿', 'AnkiConnect', 'AnkiWeb 同步', '語料資料庫', '模型設定',
    ])
  })
})
