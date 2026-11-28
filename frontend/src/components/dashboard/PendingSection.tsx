import { Link } from 'react-router-dom'
import { FilePenLine, Flame } from 'lucide-react'
import { cardsLink, DRAFT_STATUS_LABELS } from '../../lib/dashboard'
import { createFormPath, readRememberedSearch } from '../../lib/cardBrowse'
import { TINT_HOVER } from '../../lib/interactionStyles'
import { cn } from '../../lib/utils'
import type { DashboardPending } from '../../types/api'
import { SectionCard, SectionSkeleton } from './parts'

/** 待處理的一列（整列是連結）。One pending item, a link. */
const ROW = cn(
  'flex items-center gap-3 rounded-lg border p-3 text-sm transition-colors hover:border-tint-border',
  'focus-visible:border-focus focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus-ring',
  TINT_HOVER,
)

/**
 * 待處理：全站共用的建卡草稿、頑固卡。都沒有時說「沒有待處理的事」，不把區塊藏起來。
 * Pending items: the creation draft and leech cards.
 * @param props.pending - 後端的待處理區塊；讀取中為 undefined。The pending items, or undefined while loading.
 * @returns 區塊 JSX。Section JSX.
 */
export function PendingSection({ pending }: { pending: DashboardPending | undefined }) {
  const leeches = pending?.leeches
  const empty = pending && !pending.draft && !pending.leeches_error && (!leeches || leeches.count === 0)
  return (
    <SectionCard title="待處理" description="等著你處理的事">
      {!pending ? (
        <SectionSkeleton height="h-[7rem]" />
      ) : (
        <ul className="space-y-2">
          {pending.draft && (
            <li>
              <Link to={createFormPath('/', '', readRememberedSearch())} className={ROW}>
                <FilePenLine className="h-4 w-4 shrink-0" aria-hidden />
                <span className="min-w-0 flex-1">
                  建卡草稿：{pending.draft.title}
                  <span className="ml-2 text-muted-foreground">{DRAFT_STATUS_LABELS[pending.draft.status]}</span>
                </span>
              </Link>
            </li>
          )}
          {leeches && leeches.count > 0 && (
            <li>
              <Link to={cardsLink({ query: leeches.query })} className={ROW} title="Anki 標了 leech 的卡：答錯太多次">
                <Flame className="h-4 w-4 shrink-0" aria-hidden />
                <span className="min-w-0 flex-1">
                  頑固卡 <span className="font-semibold tabular-nums">{leeches.count.toLocaleString('zh-TW')}</span> 張
                </span>
              </Link>
            </li>
          )}
          {pending.leeches_error && (
            <li className="text-sm text-muted-foreground">讀不到頑固卡：{pending.leeches_error}</li>
          )}
          {empty && <li className="py-2 text-sm text-muted-foreground">沒有待處理的事</li>}
        </ul>
      )}
    </SectionCard>
  )
}
