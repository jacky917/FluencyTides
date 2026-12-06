/**
 * 劇情流程圖的聲音設定表單（計畫書 §9）：人物語音與背景音樂各一列音量，以及自動播放的等待時間。
 * 流程圖頁首的音量面板與偏好設定頁共用，改的是同一份設定（`useStoryAudioPrefs`）。
 * The story flowchart's sound settings: voice and BGM volume rows and the
 * auto-play waits, shared by the header panel and the preferences page.
 */

import { RotateCcw, Volume2, VolumeX } from 'lucide-react'
import { useAutoPrefs, useBgmPrefs, useVoicePrefs } from '../../hooks/useStoryAudioPrefs'
import { AUTO_LIMITS, DEFAULT_AUTO_PREFS, type AutoPrefs } from '../../lib/storyAudio'
import { cn } from '../../lib/utils'

/** 一列音量：開關鍵、滑桿、百分比。One volume row. */
function VolumeRow({ label, enabled, volume, onChange }: {
  label: string
  enabled: boolean
  volume: number
  onChange: (changes: { enabled?: boolean; volume?: number }) => void
}) {
  const percent = Math.round(volume * 100)
  return (
    <div className="flex items-center gap-2 text-sm">
      <button type="button" aria-pressed={enabled}
        aria-label={enabled ? `關掉${label}` : `打開${label}`} title={enabled ? `關掉${label}` : `打開${label}`}
        className="rounded p-1 hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        onClick={() => onChange({ enabled: !enabled })}>
        {enabled ? <Volume2 className="h-4 w-4" /> : <VolumeX className="h-4 w-4 text-muted-foreground" />}
      </button>
      <span className={cn('w-16 shrink-0', !enabled && 'text-muted-foreground')}>{label}</span>
      <input type="range" min={0} max={100} step={5} value={percent} disabled={!enabled}
        onChange={(e) => onChange({ volume: Number(e.target.value) / 100 })}
        className="min-w-0 flex-1 accent-primary disabled:opacity-40" aria-label={`${label}音量`} />
      <span className="w-10 shrink-0 text-right tabular-nums text-muted-foreground">{enabled ? `${percent}%` : '關'}</span>
    </div>
  )
}

/**
 * 人物語音與背景音樂的音量。Voice and BGM volume rows.
 * @param props.bgm - 是否顯示背景音樂那列（這款遊戲不能播 BGM 時傳 false）。Whether to show the BGM row.
 * @returns 表單 JSX。Form JSX.
 */
export function StoryVolumeRows({ bgm = true }: { bgm?: boolean }) {
  const [voicePrefs, setVoicePrefs] = useVoicePrefs()
  const [bgmPrefs, setBgmPrefs] = useBgmPrefs()
  return (
    <div className="space-y-1.5">
      <VolumeRow label="人物語音" enabled={voicePrefs.enabled} volume={voicePrefs.volume} onChange={setVoicePrefs} />
      {bgm && <VolumeRow label="背景音樂" enabled={bgmPrefs.enabled} volume={bgmPrefs.volume} onChange={setBgmPrefs} />}
    </div>
  )
}

/** 自動播放等待時間的欄位。The auto-play wait fields. */
const AUTO_FIELDS: { key: keyof AutoPrefs; label: string; hint: string; unit: string; scale: number }[] = [
  { key: 'voiceGap', label: '語音播完後', hint: '有語音的台詞：語音播完再等這麼久才到下一句', unit: '秒', scale: 1 },
  { key: 'baseWait', label: '沒有語音：基本', hint: '沒有語音（或語音關掉）的台詞至少等這麼久', unit: '秒', scale: 1 },
  { key: 'perChar', label: '沒有語音：每字', hint: '沒有語音的台詞每個字再加這麼久（日文字數，不算空白）', unit: '毫秒', scale: 1000 },
]

/**
 * 自動播放的等待時間。The auto-play wait settings.
 * @returns 表單 JSX。Form JSX.
 */
export function AutoPlaySettings() {
  const [prefs, setPrefs] = useAutoPrefs()
  const isDefault = AUTO_FIELDS.every(({ key }) => prefs[key] === DEFAULT_AUTO_PREFS[key])
  return (
    <div className="space-y-2">
      <div className="grid gap-2 sm:grid-cols-3">
        {AUTO_FIELDS.map(({ key, label, hint, unit, scale }) => {
          const { min, max, step } = AUTO_LIMITS[key]
          return (
            <label key={key} className="space-y-1 text-sm" title={hint}>
              <span className="block font-medium">{label}</span>
              <span className="flex items-center gap-1.5">
                <input type="number" inputMode="decimal" min={min * scale} max={max * scale} step={step * scale}
                  value={Number((prefs[key] * scale).toFixed(3))}
                  onChange={(e) => {
                    const value = e.target.valueAsNumber
                    if (Number.isFinite(value)) setPrefs({ [key]: Math.min(max, Math.max(min, value / scale)) })
                  }}
                  className="h-8 w-24 rounded-md border bg-background px-2 tabular-nums focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring" />
                <span className="text-muted-foreground">{unit}</span>
              </span>
              <span className="block text-xs text-muted-foreground">{hint}</span>
            </label>
          )
        })}
      </div>
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span>
          例：沒有語音的 20 字台詞等 {(prefs.baseWait + prefs.perChar * 20).toFixed(1)} 秒。預設照遊戲的「普通」速度（2 秒＋每字 25 毫秒）。
        </span>
        {!isDefault && (
          <button type="button" className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 hover:bg-accent hover:text-foreground"
            onClick={() => setPrefs(DEFAULT_AUTO_PREFS)}>
            <RotateCcw className="h-3 w-3" />恢復預設
          </button>
        )}
      </div>
    </div>
  )
}
