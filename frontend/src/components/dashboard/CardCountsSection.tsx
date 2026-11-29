import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Eye, EyeOff } from 'lucide-react'
import {
  cardsLink,
  readHiddenTypes,
  scopeCounts,
  stateSegments,
  typeKey,
  writeHiddenTypes,
  type ScopedCounts,
} from '../../lib/dashboard'
import { TINT_HOVER, TINT_PRESSED_OUTLINE } from '../../lib/interactionStyles'
import { cn } from '../../lib/utils'
import type { DashboardCounts, DashboardSection, DashboardTypeRow } from '../../types/api'
import { SectionCard, SectionErrorNotice, SectionSkeleton, StatTile } from './parts'

/** 鍵盤操作時的焦點外框。The keyboard focus ring. */
const FOCUS_RING = 'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring'

/** 沒有記住的清單時用的空集合。The empty set used when nothing is hidden. */
const NONE: ReadonlySet<string> = new Set()

/**
 * 卡片數量：總數、新增與狀態分布；上方的卡片類型可以點眼睛切換算不算進來（記在這個瀏覽器）。
 * 依類型、依牌組的表格在頁面最下方的 `CardBreakdownSection`。
 * Card counts: totals, recent additions, and the state breakdown, limited to the card types whose eye is
 * on (remembered in this browser). The per-type and per-deck tables are in `CardBreakdownSection`.
 * @param props.section - 後端的數量區塊；讀取中為 undefined。The section, or undefined while loading.
 * @param props.onRetry - 重新整理儀表板。Refreshes the dashboard.
 * @param props.retrying - 是否正在重新整理。Whether a refresh is running.
 * @returns 區塊 JSX。Section JSX.
 */
export function CardCountsSection({
  section,
  onRetry,
  retrying,
}: {
  section: DashboardSection<DashboardCounts> | undefined
  onRetry: () => void
  retrying: boolean
}) {
  const [stored, setStored] = useState<ReadonlySet<string>>(() => new Set(readHiddenTypes()))
  const data = section?.ok ? section.data : null
  // 只有一種類型時沒有開關可按，記住的清單不算數（不然關掉了就再也打不開）。
  // With a single type there are no toggles, so the stored list is ignored.
  const hidden = data && data.by_type.length < 2 ? NONE : stored
  const scoped = useMemo(() => (data ? scopeCounts(data, hidden) : null), [data, hidden])

  const save = (next: ReadonlySet<string>) => {
    setStored(next)
    writeHiddenTypes([...next])
  }
  const toggle = (key: string) => {
    const next = new Set(hidden)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    save(next)
  }
  const setAll = (on: boolean) => save(on || !data ? NONE : new Set(data.by_type.map(typeKey)))

  const description = !scoped?.scope && scoped?.included === 0
    ? '沒有選擇任何卡片類型'
    : scoped?.scope
      ? `只算 ${scoped.included}／${scoped.total} 種卡片類型（全部牌組）`
      : '整個收藏（全部牌組）'

  return (
    <SectionCard title="卡片數量" description={description} className="lg:col-span-2">
      {!section ? (
        <SectionSkeleton height="h-[39rem] sm:h-[26.5rem] lg:h-[21rem]" />
      ) : !section.ok ? (
        <SectionErrorNotice error={section.error} onRetry={onRetry} retrying={retrying} />
      ) : (
        scoped && (
          <div className="space-y-6">
            <TypeToggles rows={section.data.by_type} hidden={hidden} onToggle={toggle} onSetAll={setAll} />
            {scoped.included === 0 ? (
              <p className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">
                點上方的卡片類型，或按「全部開啟」，選擇要統計的範圍
              </p>
            ) : (
              <>
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                  <StatTile label="筆記" value={scoped.notes} title="筆記數" />
                  <StatTile
                    label="卡片"
                    value={scoped.cards}
                    to={cardsLink({ query: scoped.scope ?? undefined })}
                    title="卡片數；一則筆記可能產生多張卡"
                  />
                  <StatTile
                    label="最近 7 天新增"
                    value={scoped.added_7.count}
                    unit="張卡"
                    to={cardsLink({ query: scoped.added_7.query })}
                  />
                  <StatTile
                    label="最近 30 天新增"
                    value={scoped.added_30.count}
                    unit="張卡"
                    to={cardsLink({ query: scoped.added_30.query })}
                  />
                </div>
                <StateBreakdown counts={scoped} />
              </>
            )}
          </div>
        )
      )}
    </SectionCard>
  )
}

/**
 * 卡片類型的開關：眼睛睜著表示算進來；右上角一顆「全部開啟／全部關閉」（全部都開著時是關閉）。
 * 手機上兩欄、每顆至少 40px 高，按鈕之間留空隙，避免誤觸。只有一種類型時不顯示。
 * One toggle per card type (an open eye means it counts), plus one button that turns every type on, or off
 * when all are on. Two columns of 40px-tall buttons on phones so they are hard to mis-tap.
 * @param props.rows - 卡片類型。The card types.
 * @param props.hidden - 不算的類型識別鍵。The hidden type keys.
 * @param props.onToggle - 切換一種類型。Toggles one type.
 * @param props.onSetAll - 全部開啟（true）或全部關閉（false）。Turns every type on or off.
 * @returns 開關 JSX。Toggles JSX.
 */
function TypeToggles({
  rows,
  hidden,
  onToggle,
  onSetAll,
}: {
  rows: DashboardTypeRow[]
  hidden: ReadonlySet<string>
  onToggle: (key: string) => void
  onSetAll: (on: boolean) => void
}) {
  if (rows.length < 2) return null
  const allOn = rows.every((row) => !hidden.has(typeKey(row)))
  return (
    <div>
      <div className="mb-2 flex items-center justify-between gap-3">
        <h4 className="text-sm font-medium">統計範圍</h4>
        <button
          type="button"
          onClick={() => onSetAll(!allOn)}
          className={cn(
            'inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-sm text-muted-foreground transition-colors',
            FOCUS_RING,
            TINT_HOVER,
          )}
        >
          {allOn ? <EyeOff className="h-4 w-4" aria-hidden /> : <Eye className="h-4 w-4" aria-hidden />}
          {allOn ? '全部關閉' : '全部開啟'}
        </button>
      </div>
      <div className="grid grid-cols-2 gap-2 sm:flex sm:flex-wrap" role="group" aria-label="要統計的卡片類型">
        {rows.map((row) => {
          const key = typeKey(row)
          const on = !hidden.has(key)
          const Icon = on ? Eye : EyeOff
          return (
            <button
              key={key}
              type="button"
              aria-pressed={on}
              onClick={() => onToggle(key)}
              title={on ? `不統計${row.title}` : `統計${row.title}`}
              className={cn(
                'flex min-h-10 min-w-0 items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-left text-sm transition-colors sm:gap-2 sm:px-3',
                FOCUS_RING,
                TINT_PRESSED_OUTLINE,
                !on && 'text-muted-foreground',
              )}
            >
              <Icon className="h-4 w-4 shrink-0" aria-hidden />
              <span className="min-w-0 flex-1 break-words leading-tight">{row.title}</span>
              <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
                {row.cards.toLocaleString('zh-TW')}
              </span>
            </button>
          )
        })}
      </div>
    </div>
  )
}

/**
 * 卡片狀態的分布：一條堆疊橫條，下面每一種狀態一格（顏色不單獨傳達意思）。手機上一列一種狀態，
 * 整列都可以點；電腦上排成一排小磚。
 * The state breakdown: one stacked bar, then one entry per state. On phones each state is a full-width
 * tappable row; on wider screens they are small tiles in one row.
 * @param props.counts - 卡片數量（可能只算部分類型）。The counts, possibly scoped.
 * @returns 分布 JSX。Breakdown JSX.
 */
function StateBreakdown({ counts }: { counts: ScopedCounts }) {
  const segments = stateSegments(counts.states, counts.cards)
  const visible = segments.filter((segment) => segment.count > 0)
  const entry =
    'flex min-h-11 items-center justify-between gap-3 px-2 py-2 sm:block sm:min-h-0 sm:rounded-lg sm:border sm:p-3'
  return (
    <div>
      <h4 className="mb-2 text-sm font-medium">依狀態</h4>
      {visible.length > 0 ? (
        <div className="flex h-3 w-full gap-0.5" aria-hidden>
          {visible.map((segment) => (
            <div
              key={segment.key}
              className={cn('min-w-1 first:rounded-l last:rounded-r', segment.swatch)}
              style={{ flexGrow: segment.count, flexBasis: 0 }}
              title={`${segment.label}：${segment.count.toLocaleString('zh-TW')} 張`}
            />
          ))}
        </div>
      ) : (
        <div className="h-3 w-full rounded bg-muted" aria-hidden />
      )}
      <ul className="mt-3 divide-y text-sm sm:grid sm:grid-cols-3 sm:gap-3 sm:divide-y-0 lg:grid-cols-5">
        {segments.map((segment) => (
          <li key={segment.key} className="min-w-0">
            <Link
              to={cardsLink({ query: segment.query })}
              title={segment.hint}
              className={cn(entry, 'rounded-md transition-colors sm:hover:border-tint-border', FOCUS_RING, TINT_HOVER)}
            >
              <span className="flex min-w-0 items-center gap-2">
                <span className={cn('h-2.5 w-2.5 shrink-0 rounded-sm', segment.swatch)} aria-hidden />
                <span className="truncate">{segment.label}</span>
              </span>
              <span className="flex shrink-0 items-baseline gap-1.5 tabular-nums sm:mt-1">
                <span className="text-base font-semibold">{segment.count.toLocaleString('zh-TW')}</span>
                <span className="text-xs text-muted-foreground">{Math.round(segment.share * 100)}%</span>
              </span>
            </Link>
          </li>
        ))}
        {counts.states.other > 0 && (
          <li className="min-w-0" title="不屬於以上任何狀態的卡">
            <div className={entry}>
              <span className="text-muted-foreground">其他</span>
              <span className="text-base font-semibold tabular-nums sm:mt-1 sm:block">
                {counts.states.other.toLocaleString('zh-TW')}
              </span>
            </div>
          </li>
        )}
      </ul>
    </div>
  )
}
