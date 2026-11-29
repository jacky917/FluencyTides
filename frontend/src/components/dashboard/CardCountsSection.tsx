import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Eye, EyeOff } from 'lucide-react'
import {
  cardsLink,
  readHiddenTypes,
  scopeCounts,
  stateSegments,
  TABLE_LINK,
  typeKey,
  writeHiddenTypes,
  type ScopedCounts,
} from '../../lib/dashboard'
import { TINT_PRESSED_OUTLINE } from '../../lib/interactionStyles'
import { cn } from '../../lib/utils'
import type { DashboardCounts, DashboardSection, DashboardTypeRow } from '../../types/api'
import { SectionCard, SectionErrorNotice, SectionSkeleton, StatTile } from './parts'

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
  // 記住的清單若把目前所有類型都排除了（例如類型改過，或兩個分頁各關了不同的），當作全部都算，
  // 開關才不會全部停用。Hiding every current type counts as hiding none, so the toggles stay usable.
  const hidden = useMemo<ReadonlySet<string>>(
    () => (data && data.by_type.every((row) => stored.has(typeKey(row))) ? new Set() : stored),
    [data, stored],
  )
  const scoped = useMemo(() => (data ? scopeCounts(data, hidden) : null), [data, hidden])

  const toggle = (key: string) => {
    const next = new Set(hidden)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    setStored(next)
    writeHiddenTypes([...next])
  }

  const description = scoped?.scope
    ? `只算 ${scoped.included}／${scoped.total} 種卡片類型（全部牌組）`
    : '整個收藏（全部牌組）'

  return (
    <SectionCard title="卡片數量" description={description} className="lg:col-span-2">
      {!section ? (
        <SectionSkeleton height="h-[29.5rem] sm:h-[20rem] lg:h-[15.5rem]" />
      ) : !section.ok ? (
        <SectionErrorNotice error={section.error} onRetry={onRetry} retrying={retrying} />
      ) : (
        scoped && (
          <div className="space-y-6">
            <TypeToggles rows={section.data.by_type} hidden={hidden} onToggle={toggle} />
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
          </div>
        )
      )}
    </SectionCard>
  )
}

/**
 * 卡片類型的開關：眼睛睜著表示算進來。只剩一種算進來時那一顆不能關（全部關掉沒有意義）。
 * One toggle per card type; an open eye means it counts. The last counted type cannot be turned off.
 * @param props.rows - 卡片類型。The card types.
 * @param props.hidden - 不算的類型識別鍵。The hidden type keys.
 * @param props.onToggle - 切換一種類型。Toggles one type.
 * @returns 開關列 JSX。Toggle row JSX.
 */
function TypeToggles({
  rows,
  hidden,
  onToggle,
}: {
  rows: DashboardTypeRow[]
  hidden: ReadonlySet<string>
  onToggle: (key: string) => void
}) {
  if (rows.length < 2) return null
  const counted = rows.filter((row) => !hidden.has(typeKey(row))).length
  return (
    <div className="flex flex-wrap gap-2" role="group" aria-label="要統計的卡片類型">
      {rows.map((row) => {
        const key = typeKey(row)
        const on = !hidden.has(key)
        const last = on && counted <= 1
        const Icon = on ? Eye : EyeOff
        return (
          <button
            key={key}
            type="button"
            aria-pressed={on}
            disabled={last}
            onClick={() => onToggle(key)}
            title={last ? '至少要統計一種卡片類型' : on ? `不統計${row.title}` : `統計${row.title}`}
            className={cn(
              'inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-sm transition-colors',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring',
              'disabled:cursor-not-allowed',
              TINT_PRESSED_OUTLINE,
              !on && 'text-muted-foreground',
            )}
          >
            <Icon className="h-4 w-4 shrink-0" aria-hidden />
            {row.title}
            <span className="text-xs tabular-nums text-muted-foreground">{row.cards.toLocaleString('zh-TW')}</span>
          </button>
        )
      })}
    </div>
  )
}

/**
 * 卡片狀態的分布：一條堆疊橫條，下面是每一段的名稱、數量與比例（顏色不單獨傳達意思）。
 * The state breakdown: one stacked bar, with every segment named and counted below it.
 * @param props.counts - 卡片數量（可能只算部分類型）。The counts, possibly scoped.
 * @returns 分布 JSX。Breakdown JSX.
 */
function StateBreakdown({ counts }: { counts: ScopedCounts }) {
  const segments = stateSegments(counts.states, counts.cards)
  const visible = segments.filter((segment) => segment.count > 0)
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
      <ul className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 text-sm sm:grid-cols-3 lg:grid-cols-6">
        {segments.map((segment) => (
          <li key={segment.key} className="min-w-0">
            <Link to={cardsLink({ query: segment.query })} className={cn('flex items-center gap-1.5', TABLE_LINK)}>
              <span className={cn('h-2.5 w-2.5 shrink-0 rounded-sm', segment.swatch)} aria-hidden />
              <span title={segment.hint}>{segment.label}</span>
            </Link>
            <div className="pl-4 tabular-nums">
              {segment.count.toLocaleString('zh-TW')}
              <span className="ml-1 text-xs text-muted-foreground">{Math.round(segment.share * 100)}%</span>
            </div>
          </li>
        ))}
        {counts.states.other > 0 && (
          <li className="min-w-0" title="不屬於以上任何狀態的卡">
            <div className="text-muted-foreground">其他</div>
            <div className="tabular-nums">{counts.states.other.toLocaleString('zh-TW')}</div>
          </li>
        )}
      </ul>
    </div>
  )
}
