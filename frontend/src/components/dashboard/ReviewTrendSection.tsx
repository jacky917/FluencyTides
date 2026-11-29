import { useRef, useState } from 'react'
import { useElementWidth } from '../../hooks/useElementWidth'
import { barLayout, monthDay, topRoundedBarPath } from '../../lib/dashboard'
import { cn } from '../../lib/utils'
import type { DashboardReviewDay, DashboardReviews, DashboardSection } from '../../types/api'
import { SectionCard, SectionErrorNotice, SectionSkeleton } from './parts'

/** 繪圖區高度（px）。The plot height. */
const PLOT_HEIGHT = 120
/**
 * 繪圖區上緣到最高那根頂端的距離：最大值的格線畫在這裡，不貼著 SVG 的邊（標籤另外畫在繪圖區外）。
 * The gap between the plot's top and the tallest bar, where the max gridline sits.
 */
const TOP_PAD = 4

/**
 * 複習趨勢：最近 30 天每天的複習數，加上合計、平均與連續天數。
 * The review trend over the last 30 days, with the total, average and streak.
 * @param props.section - 後端的趨勢區塊；讀取中為 undefined。The section, or undefined while loading.
 * @param props.onRetry - 重新整理儀表板。Refreshes the dashboard.
 * @param props.retrying - 是否正在重新整理。Whether a refresh is running.
 * @returns 區塊 JSX。Section JSX.
 */
export function ReviewTrendSection({
  section,
  onRetry,
  retrying,
}: {
  section: DashboardSection<DashboardReviews> | undefined
  onRetry: () => void
  retrying: boolean
}) {
  // 讀到時才有 data；讀不到的原因在 section.error。data exists only when the section was read
  const data = section?.ok ? section.data : undefined
  return (
    <SectionCard
      title="複習趨勢"
      description={
        data
          ? `最近 30 天合計 ${data.total.toLocaleString('zh-TW')} 次，平均每天 ${data.average} 次，連續複習 ${data.streak} 天`
          : '最近 30 天每天的複習次數'
      }
    >
      {!section ? (
        <SectionSkeleton height="h-[9.5rem]" />
      ) : !section.ok ? (
        <SectionErrorNotice error={section.error} onRetry={onRetry} retrying={retrying} />
      ) : (
        <ReviewBarChart days={section.data.days} total={section.data.total} />
      )}
    </SectionCard>
  )
}

/**
 * 每天複習數的長條圖（手刻 SVG）：滑鼠滑過一根顯示日期與次數；今天用和背景對比較低的同色，表示還在進行中。
 * 鍵盤與螢幕閱讀器改讀下方隱藏的表格（30 根長條不各自成為 Tab 停靠點）。
 * A hand-drawn SVG bar chart: hovering a bar shows its day and count; today has less contrast, as it
 * is still going. Keyboard and screen reader users get the hidden table instead of 30 tab stops.
 * @param props.days - 每天的複習數，舊的在前、今天在最後。Reviews per day, today last.
 * @param props.total - 合計。The total.
 * @returns 圖表 JSX。Chart JSX.
 */
function ReviewBarChart({ days, total }: { days: DashboardReviewDay[]; total: number }) {
  const ref = useRef<HTMLDivElement>(null)
  const width = useElementWidth(ref)
  const [active, setActive] = useState<number | null>(null)
  const { bars, max } = barLayout(days, width, PLOT_HEIGHT - TOP_PAD)
  const activeBar = active !== null ? bars[active] : undefined
  const first = days[0]
  const last = days[days.length - 1]

  return (
    // 上方留空間給最大值標籤（它畫在繪圖區上緣之外）。Room for the max label above the plot.
    <div className="pt-5">
      <div ref={ref} className="relative" onMouseLeave={() => setActive(null)}>
        {width > 0 && (
          <svg
            width={width}
            height={PLOT_HEIGHT}
            role="img"
            aria-label={`最近 ${days.length} 天的複習次數，合計 ${total} 次`}
            className="block overflow-visible"
          >
            {/* 最大值的格線與基線 Gridline at the maximum and the baseline */}
            {max > 0 && (
              <line x1={0} x2={width} y1={TOP_PAD} y2={TOP_PAD} className="stroke-border" strokeDasharray="2 3" />
            )}
            <line x1={0} x2={width} y1={PLOT_HEIGHT} y2={PLOT_HEIGHT} className="stroke-border" />
            {bars.map((bar, index) => (
              <g key={bar.day.date}>
                {active === index && (
                  <rect x={bar.columnX} y={0} width={bar.columnWidth} height={PLOT_HEIGHT} className="fill-tint" />
                )}
                <path
                  d={topRoundedBarPath({ ...bar, y: bar.y + TOP_PAD })}
                  className={bar.isToday ? 'fill-chart-bar-today' : 'fill-chart-bar'}
                />
                {/* 比長條大的感應區，數量為 0 的日子也能滑到 A hit target larger than the bar */}
                <rect
                  x={bar.columnX}
                  y={0}
                  width={bar.columnWidth}
                  height={PLOT_HEIGHT}
                  fill="transparent"
                  onMouseEnter={() => setActive(index)}
                />
              </g>
            ))}
          </svg>
        )}
        {max > 0 && (
          <span className="pointer-events-none absolute left-0 top-0 -translate-y-full pb-0.5 text-xs tabular-nums text-muted-foreground">
            {max.toLocaleString('zh-TW')}
          </span>
        )}
        {activeBar && (
          <div
            role="tooltip"
            className="pointer-events-none absolute -top-2 z-10 -translate-x-1/2 -translate-y-full whitespace-nowrap rounded-md border bg-popover px-2 py-1 text-xs text-popover-foreground shadow"
            style={{
              left: Math.min(Math.max(activeBar.columnX + activeBar.columnWidth / 2, 48), width - 48),
            }}
          >
            {monthDay(activeBar.day.date)}
            {activeBar.isToday && '（今天，還在進行中）'}：
            <span className="font-semibold tabular-nums">{activeBar.day.count.toLocaleString('zh-TW')}</span> 次
          </div>
        )}
      </div>
      {first && last && (
        <div className="mt-1 flex justify-between text-xs text-muted-foreground">
          <span>{monthDay(first.date)}</span>
          <span>今天</span>
        </div>
      )}
      <table className="sr-only">
        <caption>最近 {days.length} 天每天的複習次數</caption>
        <thead>
          <tr>
            <th scope="col">日期</th>
            <th scope="col">次數</th>
          </tr>
        </thead>
        <tbody>
          {days.map((day) => (
            <tr key={day.date}>
              <td>{day.date}</td>
              <td>{day.count}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        <LegendSwatch className="bg-chart-bar" label="複習次數" />
        <LegendSwatch className="bg-chart-bar-today" label="今天（還在進行中）" />
      </div>
    </div>
  )
}

/**
 * 圖例的一項：色塊加文字。
 * One legend entry.
 * @param props.className - 色塊的顏色 class。The swatch colour.
 * @param props.label - 文字。The label.
 * @returns 圖例 JSX。Legend JSX.
 */
function LegendSwatch({ className, label }: { className: string; label: string }) {
  return (
    <span className="flex items-center gap-1.5">
      <span className={cn('h-2.5 w-2.5 rounded-sm', className)} aria-hidden />
      {label}
    </span>
  )
}
