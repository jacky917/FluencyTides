import { describe, expect, it } from 'vitest'
import type {
  DashboardCardStates,
  DashboardCounts,
  DashboardResponse,
  DashboardSyncFailureKind,
  DashboardTypeRow,
} from '../types/api'
import {
  BAR_GAP,
  MIN_BAR_HEIGHT,
  barLayout,
  cardsLink,
  clockTime,
  callLine,
  headerStatus,
  issueText,
  syncLine,
  monthDay,
  relativeTime,
  scopeCounts,
  shortSha,
  stateSegments,
  withTypeScope,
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

describe('scopeCounts', () => {
  const row = (
    handler: string | null,
    query: string,
    cards: number,
    states: [number, number, number, number, number],
  ): DashboardTypeRow => ({
    handler,
    title: handler ?? '其他',
    notes: { count: cards - 1, query },
    cards,
    states: { new: states[0], learn: states[1], young: states[2], mature: states[3], suspended: states[4] },
    added_7: states[0],
    added_30: states[0] + 1,
  })
  const counts: DashboardCounts = {
    notes: 17,
    cards: 20,
    states: {
      new: { count: 6, query: 'is:new' },
      learn: { count: 2, query: 'is:learn' },
      young: { count: 4, query: 'is:young' },
      mature: { count: 7, query: 'is:mature' },
      suspended: { count: 1, query: 'is:suspended' },
      other: 0,
    },
    added_7: { count: 6, query: 'added:7' },
    added_30: { count: 9, query: 'added:30' },
    by_type: [
      row('expression', '(note:"A")', 10, [4, 1, 2, 3, 0]),
      row('speaking', '(note:"B")', 6, [2, 0, 2, 2, 0]),
      row(null, '(note:"C" OR note:"D")', 4, [0, 1, 0, 2, 1]),
    ],
    by_deck: [],
  }

  it('returns the whole collection when nothing is hidden', () => {
    const scoped = scopeCounts(counts, new Set())
    expect(scoped).toMatchObject({ notes: 17, cards: 20, scope: null, included: 3, total: 3 })
    expect(scoped.states.new.query).toBe('is:new')
  })

  it('ignores hidden keys of types that no longer exist', () => {
    expect(scopeCounts(counts, new Set(['gone'])).scope).toBeNull()
  })

  it('counts nothing when every type is hidden', () => {
    const scoped = scopeCounts(counts, new Set(['expression', 'speaking', '(other)']))
    expect(scoped).toMatchObject({ notes: 0, cards: 0, scope: null, included: 0, total: 3 })
    expect(scoped.states.new.count).toBe(0)
  })

  it('adds up the counted types and limits every search to them', () => {
    const scoped = scopeCounts(counts, new Set(['speaking']))
    expect(scoped).toMatchObject({ notes: 12, cards: 14, included: 2, total: 3 })
    expect(scoped.scope).toBe('((note:"A") OR (note:"C" OR note:"D"))')
    expect(scoped.states.new).toEqual({ count: 4, query: '(is:new) ((note:"A") OR (note:"C" OR note:"D"))' })
    expect(scoped.states.mature.count).toBe(5)
    expect(scoped.states.other).toBe(0)
    expect(scoped.added_7).toEqual({ count: 4, query: '(added:7) ((note:"A") OR (note:"C" OR note:"D"))' })
    expect(scoped.added_30.count).toBe(6)
  })

  it('hides the "other" row by its key', () => {
    expect(scopeCounts(counts, new Set(['(other)'])).cards).toBe(16)
  })
})

describe('withTypeScope', () => {
  it('leaves a search alone without a scope and uses the scope alone for an empty search', () => {
    expect(withTypeScope('is:new', null)).toBe('is:new')
    expect(withTypeScope('', '(note:"A")')).toBe('(note:"A")')
    expect(withTypeScope('is:new', '(note:"A")')).toBe('(is:new) (note:"A")')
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
  const call = {
    last_success_at: null,
    last_failure_at: null,
    last_error: null,
    last_failure_source: null,
    failing: false,
    problem: null,
  }
  const ankiUp = { reachable: true as const, kind: 'ok' as const, version: 6, latency_ms: 100, error: null }
  const ankiFail = (kind: 'unreachable' | 'timeout' | 'error') =>
    ({ reachable: false as const, kind, version: null, latency_ms: null, error: 'x' })
  const healthy = (): DashboardResponse => ({
    generated_at: '2026-11-29T09:00:00+09:00',
    today: ok({} as never),
    counts: ok({} as never),
    reviews: ok({} as never),
    system: {
      git_sha: 'abc',
      anki: ankiUp,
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
  const syncFailed = (kind: DashboardSyncFailureKind, extra: Partial<DashboardResponse['system']> = {}) =>
    withSystem({ last_sync: { at: '2026-11-29T08:00:00+09:00', ok: false, kind, error: 'x' }, ...extra })
  const fine = { lastFailed: false }
  const texts = (data: DashboardResponse, state = fine) => headerStatus(data, state).issues.map((i) => i.text)

  it('is green without text when everything answered, also before the first sync', () => {
    expect(headerStatus(healthy(), fine)).toEqual({ tone: 'ok', text: null, issues: [] })
    expect(headerStatus(withSystem({ last_sync: null }), fine).tone).toBe('ok')
  })

  it('is grey while loading and red when the latest fetch failed', () => {
    expect(headerStatus(undefined, fine)).toEqual({ tone: 'loading', text: null, issues: [] })
    expect(headerStatus(healthy(), { lastFailed: true })).toMatchObject({ tone: 'error', text: '後端無法連線' })
    // 畫面上留著舊資料時說清楚是什麼時候的。Says how old the data on screen is.
    expect(headerStatus(healthy(), { lastFailed: true }).issues[0].detail).toBe(
      `目前顯示 ${clockTime(healthy().generated_at)} 的資料`,
    )
    expect(headerStatus(undefined, { lastFailed: true }).issues[0].detail).toBeUndefined()
  })

  it('is red only when the AnkiConnect check fails right now', () => {
    expect(headerStatus(withSystem({ anki: ankiFail('unreachable') }), fine)).toMatchObject({
      tone: 'error',
      text: 'Anki 無法連線',
    })
    expect(headerStatus(withSystem({ anki: ankiFail('timeout') }), fine)).toMatchObject({
      tone: 'error',
      text: 'Anki 無回應',
    })
  })

  it('shows a past sync that could not reach Anki as amber once Anki answers again', () => {
    expect(headerStatus(syncFailed('unreachable'), fine)).toMatchObject({ tone: 'warn', text: '上次同步無回應' })
    expect(headerStatus(syncFailed('timeout'), fine)).toMatchObject({ tone: 'warn', text: '上次同步無回應' })
    // Anki 現在也連不上時只寫紅燈的原因。Only the red reason while Anki is down now.
    expect(texts(syncFailed('timeout', { anki: ankiFail('timeout') }))).toEqual(['Anki 無回應'])
  })

  it('is amber with a short reason when someone has to act or something else failed', () => {
    expect(headerStatus(syncFailed('full_sync'), fine)).toMatchObject({ tone: 'warn', text: 'Anki 需要手動同步' })
    expect(headerStatus(syncFailed('not_logged_in'), fine).text).toBe('AnkiWeb 未登入')
    expect(headerStatus(syncFailed('failed'), fine).text).toBe('AnkiWeb 同步失敗')
    expect(headerStatus(withSystem({ anki: ankiFail('error') }), fine)).toMatchObject({
      tone: 'warn',
      text: 'AnkiConnect 回應異常',
    })
    expect(headerStatus(withSystem({ database: { reachable: false, error: 'x' } }), fine).text).toBe('資料庫無法連線')
    expect(headerStatus(withSystem({ text_llm: { ...call, failing: true } }), fine).text).toBe('LLM 呼叫失敗')
    expect(headerStatus(withSystem({ speech_eval: { ...call, problem: 'x' } }), fine).text).toBe('LLM 設定有誤')
    expect(headerStatus(withSystem({ llm_settings_error: 'x' }), fine).text).toBe('無法讀取模型設定')
    expect(headerStatus(healthy(), { lastFailed: false, syncRequestError: '502' })).toMatchObject({
      tone: 'warn',
      text: '同步請求失敗',
      issues: [{ text: '同步請求失敗', detail: '502' }],
    })
  })

  it('treats a sync kind it does not know as a failure', () => {
    const unknown = withSystem({
      last_sync: { at: 'x', ok: false, kind: 'something_new' as DashboardSyncFailureKind, error: 'x' },
    })
    expect(headerStatus(unknown, fine)).toMatchObject({ tone: 'warn', text: 'AnkiWeb 同步失敗' })
  })

  it('lists failed sections, leeches and the draft, with the sections in the tooltip only', () => {
    const data = healthy()
    const status = headerStatus(
      { ...data, counts: down, pending: { ...data.pending, draft_error: 'x', leeches: down } },
      fine,
    )
    expect(status.text).toBe('無法讀取建卡草稿')
    expect(status.issues).toEqual([{ text: '無法讀取建卡草稿' }, { text: '部分資料無法讀取', detail: '卡片數量、頑固卡' }])
    expect(issueText(status.issues[1])).toBe('部分資料無法讀取（卡片數量、頑固卡）')
  })

  it('shows the most important reason and lists every issue', () => {
    const data = syncFailed('full_sync', { database: { reachable: false, error: 'x' } })
    expect(headerStatus({ ...data, reviews: down }, fine).text).toBe('Anki 需要手動同步')
    expect(texts({ ...data, reviews: down })).toEqual(['Anki 需要手動同步', '資料庫無法連線', '部分資料無法讀取'])
  })

  it('does not list the sections again while Anki is down, but still lists the draft', () => {
    const data = withSystem({ anki: ankiFail('unreachable') })
    expect(texts({ ...data, today: down, pending: { ...data.pending, draft_error: 'x' } })).toEqual([
      'Anki 無法連線',
      '無法讀取建卡草稿',
    ])
  })
})

describe('system lines', () => {
  const now = new Date('2026-11-29T09:00:00+09:00')
  const at = '2026-11-29T08:57:00+09:00'
  const failedSync = (kind: DashboardSyncFailureKind) => ({ at, ok: false as const, kind, error: '原因' })

  it('colours the sync line, keeps long explanations behind "!", and is never red for a past sync', () => {
    expect(syncLine(null, now)).toMatchObject({ tone: 'idle', status: '尚未同步' })
    expect(syncLine({ at, ok: true, kind: 'ok', error: null }, now)).toEqual({
      tone: 'ok',
      status: '3 分鐘前同步完成',
      detail: null,
    })
    expect(syncLine(failedSync('full_sync'), now)).toEqual({
      tone: 'warn',
      status: '需要手動同步',
      detail: null,
      explain: '原因',
    })
    expect(syncLine(failedSync('not_logged_in'), now).tone).toBe('warn')
    expect(syncLine(failedSync('unreachable'), now)).toMatchObject({ tone: 'warn', status: '3 分鐘前同步時無法連線' })
    expect(syncLine(failedSync('timeout'), now)).toMatchObject({ tone: 'warn', status: '3 分鐘前同步時無回應' })
    expect(syncLine(failedSync('failed'), now)).toEqual({
      tone: 'warn',
      status: '3 分鐘前同步失敗',
      detail: null,
      explain: '原因（請到電腦版 Anki 手動同步一次確認）',
    })
  })

  it('shows a model call by its latest result, settings problems first, the model only on hover', () => {
    const base = {
      last_success_at: null,
      last_failure_at: null,
      last_error: null,
      last_failure_source: null,
      failing: false,
      problem: null,
    }
    expect(callLine(base, now)).toEqual({ tone: 'idle', status: '啟動後尚未使用', detail: null })
    expect(callLine({ ...base, last_success_at: at }, now).status).toBe('3 分鐘前成功')
    expect(
      callLine({ ...base, last_failure_at: at, last_error: '認證過期', last_failure_source: '(x) m', failing: true }, now),
    ).toEqual({ tone: 'warn', status: '3 分鐘前失敗', detail: null, explain: '認證過期', title: '失敗來源：(x) m' })
    expect(callLine({ ...base, failing: true, problem: '套件未安裝' }, now)).toEqual({
      tone: 'warn',
      status: '設定有誤',
      detail: null,
      explain: '套件未安裝',
    })
  })
})
