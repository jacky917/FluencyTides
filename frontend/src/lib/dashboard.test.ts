import { describe, expect, it } from 'vitest'
import type { DashboardCardStates, DashboardResponse, DashboardSyncStatus } from '../types/api'
import {
  BAR_GAP,
  MIN_BAR_HEIGHT,
  barLayout,
  cardsLink,
  clockTime,
  callLine,
  headerStatus,
  syncLine,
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

describe('header status', () => {
  const ok = <T,>(data: T) => ({ ok: true as const, data, error: null })
  const down = { ok: false as const, data: null, error: { code: 'ANKI_ERROR' as const, message: 'x' } }
  const call = { last_success_at: null, last_failure_at: null, last_error: null, failing: false, problem: null }
  const healthy = (): DashboardResponse => ({
    generated_at: '2026-11-29T09:00:00+09:00',
    today: ok({} as never),
    counts: ok({} as never),
    reviews: ok({} as never),
    system: {
      git_sha: 'abc',
      anki: { reachable: true, kind: 'ok', version: 6, latency_ms: 100, error: null },
      last_sync: { at: '2026-11-29T08:00:00+09:00', ok: true, kind: 'ok', error: null },
      database: { reachable: true, error: null },
      text_llm: { ...call },
      speech_eval: { ...call },
      llm_settings_error: null,
    },
    pending: { draft: null, draft_error: null, leeches: ok({ count: 0, query: 'tag:leech' }) },
  })
  const withSystem = (system: Partial<DashboardResponse['system']>): DashboardResponse => {
    const data = healthy()
    return { ...data, system: { ...data.system, ...system } }
  }
  const syncKind = (kind: DashboardSyncStatus['kind']) =>
    withSystem({ last_sync: { at: '2026-11-29T08:00:00+09:00', ok: kind === 'ok', kind, error: 'x' } })

  it('is green without text when everything answered, also before the first sync', () => {
    expect(headerStatus(healthy(), false)).toEqual({ tone: 'ok', text: null, issues: [] })
    expect(headerStatus(withSystem({ last_sync: null }), false).tone).toBe('ok')
  })

  it('is grey while loading and red when the latest fetch failed', () => {
    expect(headerStatus(undefined, false)).toEqual({ tone: 'loading', text: null, issues: [] })
    expect(headerStatus(healthy(), true)).toMatchObject({ tone: 'error', text: '後端連不上' })
  })

  it('is red only when Anki cannot be reached at all', () => {
    const unreachable = withSystem({ anki: { reachable: false, kind: 'unreachable', version: null, latency_ms: null, error: 'x' } })
    const timeout = withSystem({ anki: { reachable: false, kind: 'timeout', version: null, latency_ms: null, error: 'x' } })
    expect(headerStatus(unreachable, false)).toMatchObject({ tone: 'error', text: 'Anki連不上' })
    expect(headerStatus(timeout, false)).toMatchObject({ tone: 'error', text: 'Anki沒有回應' })
    expect(headerStatus(syncKind('timeout'), false)).toMatchObject({ tone: 'error', text: 'Anki沒有回應' })
  })

  it('is amber with a short reason when someone has to act or something else failed', () => {
    expect(headerStatus(syncKind('full_sync'), false)).toMatchObject({ tone: 'warn', text: 'Anki需要手動同步' })
    expect(headerStatus(syncKind('not_logged_in'), false)).toMatchObject({ tone: 'warn', text: 'Anki未登入AnkiWeb' })
    expect(headerStatus(syncKind('failed'), false)).toMatchObject({ tone: 'warn', text: '同步失敗' })
    expect(headerStatus(withSystem({ database: { reachable: false, error: 'x' } }), false).text).toBe('資料庫連不上')
    expect(headerStatus(withSystem({ text_llm: { ...call, failing: true } }), false).text).toBe('LLM最近失敗')
    expect(headerStatus(withSystem({ speech_eval: { ...call, problem: 'x' } }), false).text).toBe('LLM設定有問題')
    expect(headerStatus({ ...healthy(), counts: down }, false)).toMatchObject({
      tone: 'warn',
      text: '部分資料讀不到',
      issues: ['部分資料讀不到（卡片數量）'],
    })
  })

  it('shows the most important reason and lists every issue', () => {
    const data = { ...syncKind('full_sync'), reviews: down }
    const status = headerStatus({ ...data, system: { ...data.system, database: { reachable: false, error: 'x' } } }, false)
    expect(status.text).toBe('Anki需要手動同步')
    expect(status.issues).toEqual(['Anki需要手動同步', '資料庫連不上', '部分資料讀不到（複習趨勢）'])
  })

  it('does not list the sections again when Anki is down', () => {
    const data = withSystem({ anki: { reachable: false, kind: 'unreachable', version: null, latency_ms: null, error: 'x' } })
    expect(headerStatus({ ...data, today: down }, false).issues).toEqual(['Anki連不上'])
  })
})

describe('system lines', () => {
  const now = new Date('2026-11-29T09:00:00+09:00')
  const sync = (kind: 'ok' | 'full_sync' | 'not_logged_in' | 'unreachable' | 'timeout' | 'failed') => ({
    at: '2026-11-29T08:57:00+09:00',
    ok: kind === 'ok',
    kind,
    error: kind === 'ok' ? null : '原因',
  })

  it('colours the sync line like the header light', () => {
    expect(syncLine(null, now)).toMatchObject({ tone: 'idle', status: '這次啟動後還沒同步' })
    expect(syncLine(sync('ok'), now)).toEqual({ tone: 'ok', status: '3 分鐘前成功', detail: null })
    expect(syncLine(sync('full_sync'), now)).toEqual({ tone: 'warn', status: '需要手動同步', detail: '原因' })
    expect(syncLine(sync('not_logged_in'), now).tone).toBe('warn')
    expect(syncLine(sync('unreachable'), now).tone).toBe('error')
    expect(syncLine(sync('timeout'), now)).toMatchObject({ tone: 'error', status: 'Anki 沒有回應' })
    expect(syncLine(sync('failed'), now)).toEqual({ tone: 'warn', status: '3 分鐘前失敗', detail: '原因' })
  })

  it('shows a model call by its latest result, settings problems first', () => {
    const base = { last_success_at: null, last_failure_at: null, last_error: null, failing: false, problem: null }
    expect(callLine(base, now)).toEqual({ tone: 'idle', status: '這次啟動後還沒用過', detail: null })
    expect(callLine({ ...base, last_success_at: '2026-11-29T08:57:00+09:00' }, now).status).toBe('3 分鐘前成功')
    expect(
      callLine({ ...base, last_failure_at: '2026-11-29T08:57:00+09:00', last_error: '認證過期', failing: true }, now),
    ).toEqual({ tone: 'warn', status: '3 分鐘前失敗', detail: '認證過期' })
    expect(callLine({ ...base, failing: true, problem: '套件未安裝' }, now)).toEqual({
      tone: 'warn',
      status: '設定有問題',
      detail: '套件未安裝',
    })
  })
})
