/**
 * 儀表板的純函式：跳到卡片頁的網址、時間與版本的顯示、卡片狀態分段、長條圖的幾何
 * （`docs/archive/dashboard_stats_FEAT_2026-11-28.md`）。
 * Pure helpers for the dashboard: card page links, time and version display,
 * the state breakdown, and the bar chart geometry.
 */

import type {
  DashboardCallStatus,
  DashboardCardStates,
  DashboardCount,
  DashboardCounts,
  DashboardResponse,
  DashboardReviewDay,
  DashboardSyncStatus,
  DashboardTypeRow,
  DraftStatus,
} from '../types/api'
import { DASHBOARD_ENTRY_PARAM, DASHBOARD_ENTRY_VALUE } from './cardBrowse'

/**
 * 卡片頁的網址：帶 Anki 搜尋語句（卡片頁會再加上 `deck:*`）或牌組，加上儀表板的標記。
 * 有標記時卡片頁不套記住的篩選，也不跳回上次的位置（都沒有時就是整個收藏）。
 * The card page URL with a search or a deck, plus the dashboard marker, so the
 * card page skips its stored filters and does not restore the last position.
 * @param link - 搜尋語句與牌組；都沒有時列出整個收藏。The search and deck; neither lists everything.
 * @returns 路徑與參數。The path with its query.
 */
export function cardsLink(link: { query?: string; deck?: string }): string {
  const params = new URLSearchParams()
  if (link.deck) params.set('deck', link.deck)
  if (link.query) params.set('q', link.query)
  params.set(DASHBOARD_ENTRY_PARAM, DASHBOARD_ENTRY_VALUE)
  return `/cards?${params.toString()}`
}

/**
 * 部署版本的短 sha；本機執行（`unknown` 或空的）時為 null。
 * The short commit sha, or null for local runs.
 * @param sha - 後端回報的 sha。The reported sha.
 * @returns 7 碼 sha 或 null。Seven characters, or null.
 */
export function shortSha(sha: string): string | null {
  if (!sha || sha === 'unknown') return null
  return sha.slice(0, 7)
}

/**
 * 「3 分鐘前」之類的相對時間；未來的時間（時鐘不準）當作剛剛。
 * A relative time such as "3 minutes ago"; future times count as just now.
 * @param iso - ISO 8601 時間。The time.
 * @param now - 現在。Now.
 * @returns 中文的相對時間。The relative time in Chinese.
 */
export function relativeTime(iso: string, now: Date): string {
  const seconds = Math.floor((now.getTime() - new Date(iso).getTime()) / 1000)
  if (Number.isNaN(seconds)) return iso
  if (seconds < 60) return '剛剛'
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} 分鐘前`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} 小時前`
  return `${Math.floor(hours / 24)} 天前`
}

/**
 * 時間的「時:分」（瀏覽器的時區，24 小時制）。
 * Hours and minutes in the browser's time zone.
 * @param iso - ISO 8601 時間。The time.
 * @returns 例如 `09:12`。For example `09:12`.
 */
export function clockTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

/**
 * `YYYY-MM-DD` 轉成「11/27」。
 * Formats a day as month/day.
 * @param day - `YYYY-MM-DD`。The day.
 * @returns 月/日（不補零）。Month/day without padding.
 */
export function monthDay(day: string): string {
  const [, month, date] = day.split('-')
  if (!month || !date) return day
  return `${Number(month)}/${Number(date)}`
}

/** 頁首燈號的顏色。The header light's colour. */
export type HeaderTone = 'loading' | 'ok' | 'warn' | 'error'

/** 頁首燈號的一個問題：燈號旁的簡短文字與滑過時的細節。One issue of the header light. */
export interface HeaderIssue {
  /** 燈號右邊顯示的簡短文字（中文 8 字左右）。The short text next to the light. */
  text: string
  /** 滑過時附在後面的細節，例如讀不到的區塊。Extra detail for the tooltip. */
  detail?: string
}

/** 頁首燈號：顏色、燈號右邊的簡短原因與所有問題。The header light. */
export interface HeaderStatus {
  tone: HeaderTone
  /** 燈號右邊的一行原因（最重要的那一個）；綠燈與灰燈時為 null。The reason shown next to the light. */
  text: string | null
  /** 所有問題，依重要程度；滑過時列出。Every issue, most important first. */
  issues: HeaderIssue[]
}

/** 各區塊的名稱，給「部分資料無法讀取」列出是哪些。Section names for the partial-failure issue. */
const SECTION_NAMES: readonly [keyof Pick<DashboardResponse, 'today' | 'reviews' | 'counts'>, string][] = [
  ['today', '今日'],
  ['reviews', '複習趨勢'],
  ['counts', '卡片數量'],
]

/**
 * 最後一次同步留下的問題（頁首用）。同步紀錄只在下一次同步才更新，所以它的「連不上」「沒有回應」只算黃燈，
 * 現在連不連得到看 AnkiConnect 的檢查結果。
 * The issue a past sync left; its "unreachable" and "timeout" are amber, since only the probe tells the present.
 * @param sync - 最後一次同步；還沒同步過時為 null。The last sync, or null.
 * @returns 問題；沒有問題時為 null。The issue, or null.
 */
function syncIssue(sync: DashboardSyncStatus | null): HeaderIssue | null {
  if (!sync || sync.ok) return null
  switch (sync.kind) {
    case 'full_sync':
      return { text: 'Anki 需要手動同步' }
    case 'not_logged_in':
      return { text: 'AnkiWeb 未登入' }
    case 'unreachable':
    case 'timeout':
      return { text: '上次同步無回應' }
    default:
      // failed，以及之後新增、這裡還不認得的原因：一律當成失敗。Unknown kinds count as failures too.
      return { text: 'AnkiWeb 同步失敗' }
  }
}

/**
 * 頁首燈號的判斷（`docs/wip/dashboard_health_FEAT_2026-11-29.md` D4）：紅燈只給「現在」完全連不上
 * （後端讀不到，或 AnkiConnect 的檢查連不上、沒有回應）；需要人工處理與其他問題是黃燈。燈號右邊只寫最重要的
 * 一個原因，滑過時列出全部。
 * The header light: red only when the backend or Anki cannot be reached right now, amber for everything
 * else that went wrong; the most important reason is shown, all of them in the tooltip.
 * @param data - 儀表板；還沒有資料時為 undefined。The dashboard, or undefined before the first load.
 * @param state.lastFailed - 最近一次讀取（自動重抓或重新整理）是否失敗。Whether the latest fetch failed.
 * @param state.syncRequestError - 這次按重新整理時，同步請求本身失敗的原因。Why the sync request failed.
 * @returns 燈號的顏色、原因與所有問題。The light's colour, reason, and issues.
 */
export function headerStatus(
  data: DashboardResponse | undefined,
  state: { lastFailed: boolean; syncRequestError?: string | null },
): HeaderStatus {
  if (state.lastFailed) {
    // 已經有資料時畫面上留著舊資料，要說清楚是什麼時候的。Old data stays on screen; say how old.
    const detail = data ? `目前顯示 ${clockTime(data.generated_at)} 的資料` : undefined
    return { tone: 'error', text: '後端無法連線', issues: [{ text: '後端無法連線或回應錯誤', detail }] }
  }
  if (!data) return { tone: 'loading', text: null, issues: [] }

  const { system, pending } = data
  const errors: HeaderIssue[] = []
  const warnings: HeaderIssue[] = []
  const ankiDown = system.anki.kind === 'unreachable' || system.anki.kind === 'timeout'
  if (system.anki.kind === 'unreachable') errors.push({ text: 'Anki 無法連線' })
  if (system.anki.kind === 'timeout') errors.push({ text: 'Anki 無回應' })

  if (state.syncRequestError) warnings.push({ text: '同步請求失敗', detail: state.syncRequestError })
  const fromSync = syncIssue(system.last_sync)
  // Anki 現在就連不上時，上次同步的「沒回應」不另外列。Not repeated while Anki is down right now.
  if (fromSync && !(ankiDown && fromSync.text === '上次同步無回應')) warnings.push(fromSync)
  if (system.anki.kind === 'error') warnings.push({ text: 'AnkiConnect 回應異常' })
  if (!system.database.reachable) warnings.push({ text: '資料庫無法連線' })
  if (system.text_llm.failing || system.speech_eval.failing) warnings.push({ text: 'LLM 呼叫失敗' })
  if (system.text_llm.problem || system.speech_eval.problem) warnings.push({ text: 'LLM 設定有誤' })
  if (system.llm_settings_error) warnings.push({ text: '無法讀取模型設定' })
  if (pending.draft_error) warnings.push({ text: '無法讀取建卡草稿' })
  // Anki 現在連不上時各區塊一定讀不到，原因已經在紅燈裡，不另外列。Sections fail anyway while Anki is down.
  if (!ankiDown) {
    const failed = SECTION_NAMES.filter(([key]) => !data[key].ok).map(([, name]) => name)
    if (!pending.leeches.ok) failed.push('頑固卡')
    if (failed.length > 0) warnings.push({ text: '部分資料無法讀取', detail: failed.join('、') })
  }

  const issues = [...errors, ...warnings]
  if (errors.length > 0) return { tone: 'error', text: errors[0].text, issues }
  if (warnings.length > 0) return { tone: 'warn', text: warnings[0].text, issues }
  return { tone: 'ok', text: null, issues: [] }
}

/**
 * 問題清單的一行文字（滑過時的提示用）。
 * One issue as tooltip text.
 * @param issue - 問題。The issue.
 * @returns 文字，有細節時附在括號裡。The text, with the detail in parentheses.
 */
export function issueText(issue: HeaderIssue): string {
  return issue.detail ? `${issue.text}（${issue.detail}）` : issue.text
}

/** 系統狀態一列的內容（顏色、狀態文字、細節、滑過時的說明）。One line of the system status. */
export interface StatusLineContent {
  tone: 'ok' | 'warn' | 'error' | 'idle'
  status: string
  detail: string | null
  /** 滑過狀態時的說明，例如失敗的模型。The tooltip, for example the model that failed. */
  title?: string
  /** 太長、收在「!」裡的說明（錯誤訊息、處理建議）。The long explanation behind "!". */
  explain?: string
}

/**
 * 「AnkiWeb 同步」那一列：要人工處理、上次同步時連不上都是黃色（現在連不連得到看 AnkiConnect 那一列）。
 * The AnkiWeb sync line; a past sync's problems are amber, the AnkiConnect line tells the present.
 * @param sync - 最後一次同步；尚未同步時為 null。The last sync, or null.
 * @param now - 現在（算相對時間）。Now, for relative times.
 * @returns 這一列的內容。The line.
 */
export function syncLine(sync: DashboardSyncStatus | null, now: Date): StatusLineContent {
  if (!sync) return { tone: 'idle', status: '尚未同步', detail: '按右上角「重新整理」即可同步' }
  const when = relativeTime(sync.at, now)
  if (sync.ok) return { tone: 'ok', status: `${when}同步完成`, detail: null }
  switch (sync.kind) {
    case 'full_sync':
      return { tone: 'warn', status: '需要手動同步', detail: null, explain: sync.error }
    case 'not_logged_in':
      return { tone: 'warn', status: '未登入 AnkiWeb', detail: null, explain: sync.error }
    case 'unreachable':
      return { tone: 'warn', status: `${when}同步時無法連線`, detail: null, explain: sync.error }
    case 'timeout':
      return { tone: 'warn', status: `${when}同步時無回應`, detail: null, explain: sync.error }
    default:
      return {
        tone: 'warn',
        status: `${when}同步失敗`,
        detail: null,
        explain: `${sync.error}（請到電腦版 Anki 手動同步一次確認）`,
      }
  }
}

/**
 * 「文字 LLM」「語音評分」那一列：依真實呼叫的最近一次結果，不寫模型名稱（失敗的模型只放在滑過的說明）。
 * A model call line, from the latest real call; the failing model only appears in the tooltip.
 * @param call - 呼叫狀態。The call status.
 * @param now - 現在（算相對時間）。Now, for relative times.
 * @returns 這一列的內容。The line.
 */
export function callLine(call: DashboardCallStatus, now: Date): StatusLineContent {
  if (call.problem) return { tone: 'warn', status: '設定有誤', detail: null, explain: call.problem }
  if (call.failing && call.last_failure_at) {
    return {
      tone: 'warn',
      status: `${relativeTime(call.last_failure_at, now)}失敗`,
      detail: null,
      explain: call.last_error ?? undefined,
      title: call.last_failure_source ? `失敗來源：${call.last_failure_source}` : undefined,
    }
  }
  if (call.last_success_at) return { tone: 'ok', status: `${relativeTime(call.last_success_at, now)}成功`, detail: null }
  return { tone: 'idle', status: '啟動後尚未使用', detail: null }
}

/** 建卡草稿的狀態名稱。Display names of the draft statuses. */
export const DRAFT_STATUS_LABELS: Record<DraftStatus, string> = {
  generating: '生成中',
  ready: '待確認',
  failed: '生成失敗',
  creating: '建立中',
  form_creating: '填表建卡中',
}

/** 卡片狀態的一段（狀態分布條與圖例共用）。One segment of the state breakdown. */
export interface StateSegment extends DashboardCount {
  key: Exclude<keyof DashboardCardStates, 'other'>
  label: string
  /** 補充說明（滑過時顯示）。A longer description. */
  hint: string
  /** 色塊的 class（用 token）。The swatch class, a token. */
  swatch: string
  /**
   * 佔總卡片數的比例，0 到 1；總數為 0 時都是 0。有「其他」時五段加起來小於 1。
   * The share of the card total; the five add up to less than 1 when there are "other" cards.
   */
  share: number
}

/** 狀態的固定順序與名稱；顏色依 dataviz 類別色盤的順序，不可依數量重排。The fixed order. */
const STATE_ORDER: readonly Omit<StateSegment, 'count' | 'query' | 'share'>[] = [
  { key: 'new', label: '新卡', hint: '還沒學過', swatch: 'bg-state-new' },
  { key: 'learn', label: '學習中', hint: '學習中與重新學習中', swatch: 'bg-state-learn' },
  { key: 'young', label: '年輕', hint: '複習間隔少於 21 天', swatch: 'bg-state-young' },
  { key: 'mature', label: '成熟', hint: '複習間隔 21 天以上', swatch: 'bg-state-mature' },
  { key: 'suspended', label: '暫停', hint: '已暫停，不會出現在複習中', swatch: 'bg-state-suspended' },
]

/**
 * 卡片狀態的分段，依固定順序；比例以總卡片數計算。
 * The state segments in their fixed order, with shares of the card total.
 * @param states - 後端的狀態數量。The state counts.
 * @param total - 總卡片數。The card total.
 * @returns 五段。The five segments.
 */
export function stateSegments(states: DashboardCardStates, total: number): StateSegment[] {
  return STATE_ORDER.map((meta) => {
    const { count, query } = states[meta.key]
    return { ...meta, count, query, share: total > 0 ? count / total : 0 }
  })
}

/** 儀表板清單與表格裡可點的文字（滑過加底線）。A link inside the dashboard's lists and tables. */
export const TABLE_LINK = 'underline-offset-4 hover:text-tint-foreground hover:underline'

/** 「其他」類型（沒有 handler）的識別鍵。The key of the "other" card type, which has no handler. */
export const OTHER_TYPE_KEY = '(other)'

/**
 * 卡片類型的識別鍵：handler 名稱，「其他」用 `OTHER_TYPE_KEY`。
 * A card type's key: its handler name, or `OTHER_TYPE_KEY`.
 * @param row - 卡片類型那一列。The type row.
 * @returns 識別鍵。The key.
 */
export function typeKey(row: DashboardTypeRow): string {
  return row.handler ?? OTHER_TYPE_KEY
}

/** 卡片數量區塊不算的卡片類型存在 localStorage 的鍵。localStorage key of the hidden card types. */
export const HIDDEN_TYPES_KEY = 'dashboard_hidden_types'

/**
 * 讀出卡片數量區塊不算的卡片類型；讀不到或格式不對時當作全部都算。
 * Reads the hidden card types; anything unreadable means none are hidden.
 * @returns 類型識別鍵。The type keys.
 */
export function readHiddenTypes(): string[] {
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(HIDDEN_TYPES_KEY) ?? '[]')
    return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
  } catch {
    return []
  }
}

/**
 * 記下卡片數量區塊不算的卡片類型（存不了時略過，只影響下次打開時是否還記得）。
 * Stores the hidden card types, ignoring failures.
 * @param keys - 類型識別鍵。The type keys.
 */
export function writeHiddenTypes(keys: readonly string[]): void {
  try {
    window.localStorage.setItem(HIDDEN_TYPES_KEY, JSON.stringify(keys))
  } catch {
    // 只影響下次打開時是否還記得
  }
}

/**
 * 在搜尋語句後面加上類型範圍；沒有範圍時原樣回傳。
 * Adds the type scope to a search; unchanged without one.
 * @param query - 搜尋語句，可為空字串。The search, possibly empty.
 * @param scope - 類型範圍的搜尋語句，或 null。The scope, or null.
 * @returns 搜尋語句。The search.
 */
export function withTypeScope(query: string, scope: string | null): string {
  if (!scope) return query
  return query ? `(${query}) ${scope}` : scope
}

/** 只算部分卡片類型時的卡片數量。The card counts limited to some card types. */
export interface ScopedCounts extends Omit<DashboardCounts, 'by_type' | 'by_deck'> {
  /** 類型範圍的搜尋語句；全部類型都算或都不算時為 null。The type scope; null when every type or none counts. */
  scope: string | null
  /** 有算進去的類型數與全部類型數。How many types count, out of all. */
  included: number
  total: number
}

/**
 * 只算沒被排除的卡片類型時的數量：把這些類型的數量加起來，每個搜尋語句加上類型範圍。沒有排除任何類型
 * （或排除的類型已經不存在）時原樣回傳整個收藏的數量；全部都被排除時數量都是 0、`included` 為 0。
 * The counts for the card types not hidden: their rows added up, every search limited to them. Returns the
 * collection's counts unchanged when nothing (that still exists) is hidden; all zeros when everything is.
 * @param counts - 後端的卡片數量。The counts.
 * @param hidden - 不算的類型識別鍵。The hidden type keys.
 * @returns 只算這些類型的數量。The scoped counts.
 */
export function scopeCounts(counts: DashboardCounts, hidden: ReadonlySet<string>): ScopedCounts {
  const rows = counts.by_type.filter((row) => !hidden.has(typeKey(row)))
  const total = counts.by_type.length
  if (rows.length === total) {
    const { notes, cards, states, added_7, added_30 } = counts
    return { notes, cards, states, added_7, added_30, scope: null, included: total, total }
  }
  const scope = rows.length > 0 ? `(${rows.map((row) => row.notes.query).join(' OR ')})` : null
  const sum = (pick: (row: DashboardTypeRow) => number) => rows.reduce((acc, row) => acc + pick(row), 0)
  const scoped = (count: number, query: string): DashboardCount => ({ count, query: withTypeScope(query, scope) })
  const cards = sum((row) => row.cards)
  const states = {
    new: scoped(sum((row) => row.states.new), counts.states.new.query),
    learn: scoped(sum((row) => row.states.learn), counts.states.learn.query),
    young: scoped(sum((row) => row.states.young), counts.states.young.query),
    mature: scoped(sum((row) => row.states.mature), counts.states.mature.query),
    suspended: scoped(sum((row) => row.states.suspended), counts.states.suspended.query),
  }
  const stateTotal = Object.values(states).reduce((acc, item) => acc + item.count, 0)
  return {
    notes: sum((row) => row.notes.count),
    cards,
    states: { ...states, other: Math.max(0, cards - stateTotal) },
    added_7: scoped(sum((row) => row.added_7), counts.added_7.query),
    added_30: scoped(sum((row) => row.added_30), counts.added_30.query),
    scope,
    included: rows.length,
    total,
  }
}

/** 長條圖的一根。One bar of the review chart. */
export interface BarGeometry {
  day: DashboardReviewDay
  /** 這一欄（含間隔）的左緣。The column's left edge. */
  columnX: number
  columnWidth: number
  x: number
  width: number
  /** 長條頂端；數量為 0 時等於基線，高度 0。The bar's top. */
  y: number
  height: number
  isToday: boolean
}

/** 長條之間的間隔（px）。The gap between bars. */
export const BAR_GAP = 2
/** 有數量時最矮的高度，避免 1 次複習看不見。The minimum height of a non-zero bar. */
export const MIN_BAR_HEIGHT = 2

/**
 * 算出每一根長條的位置；最後一天是今天。長條從基線往上長，最高的一根頂到 `height`。
 * Lays out the bars; the last day is today and the tallest bar reaches the top.
 * @param days - 每天的複習數，舊的在前。Reviews per day, oldest first.
 * @param width - 繪圖區寬度。The plot width.
 * @param height - 繪圖區高度（基線在最下面）。The plot height; the baseline is at the bottom.
 * @returns 每一根的幾何，與刻度用的最大值。The bars and the maximum value.
 */
export function barLayout(
  days: DashboardReviewDay[],
  width: number,
  height: number,
): { bars: BarGeometry[]; max: number } {
  const max = Math.max(0, ...days.map((day) => day.count))
  if (days.length === 0 || width <= 0) return { bars: [], max }
  const columnWidth = width / days.length
  const barWidth = Math.max(1, columnWidth - BAR_GAP)
  const bars = days.map((day, index) => {
    const barHeight = max > 0 && day.count > 0 ? Math.max(MIN_BAR_HEIGHT, (day.count / max) * height) : 0
    return {
      day,
      columnX: index * columnWidth,
      columnWidth,
      x: index * columnWidth + (columnWidth - barWidth) / 2,
      width: barWidth,
      y: height - barHeight,
      height: barHeight,
      isToday: index === days.length - 1,
    }
  })
  return { bars, max }
}

/**
 * 只有上方兩角是圓角的長條路徑（底部貼著基線）；圓角不超過寬度的一半，也不超過高度
 * （只有上方兩角，高度不必減半）。
 * An SVG path for a bar rounded only at its top; the radius is capped at half the width and the full height.
 * @param bar - 長條的位置與大小。The bar.
 * @param radius - 圓角半徑。The corner radius.
 * @returns SVG path 的 `d`；高度為 0 時是空字串。The path, or '' for a zero-height bar.
 */
export function topRoundedBarPath(bar: Pick<BarGeometry, 'x' | 'y' | 'width' | 'height'>, radius = 4): string {
  if (bar.height <= 0 || bar.width <= 0) return ''
  const r = Math.min(radius, bar.width / 2, bar.height)
  const { x, y, width, height } = bar
  const bottom = y + height
  return [
    `M${x},${bottom}`,
    `V${y + r}`,
    `Q${x},${y} ${x + r},${y}`,
    `H${x + width - r}`,
    `Q${x + width},${y} ${x + width},${y + r}`,
    `V${bottom}`,
    'Z',
  ].join(' ')
}
