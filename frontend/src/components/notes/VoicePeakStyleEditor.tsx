import { ChevronRight } from 'lucide-react'
import { draftSummary, formatStyleValue, hasChangedParameters, type SegmentDraft } from '../../lib/tts'
import type { StyleRange, VoicePeakControls } from '../../types/api'

/** {@link VoicePeakStyleEditor} 的 props。Props of {@link VoicePeakStyleEditor}. */
interface VoicePeakStyleEditorProps {
  controls: VoicePeakControls
  /** 切好的句子；和 `drafts` 一一對應。The sentences, one per draft. */
  sentences: string[]
  drafts: SegmentDraft[]
  onChange: (drafts: SegmentDraft[]) => void
  disabled?: boolean
}

/**
 * VOICEPEAK 的念法（tts_emotion 計畫書 §4.8）：每句一組情緒滑桿（日文原文），語速、音高、停頓、音量收在「詳細」裡，
 * 有不是預設的值時自動展開。只有一句時直接顯示；多句時每句一列，可以收合，收合時顯示這句調了什麼。
 * The VOICEPEAK reading-style editor: emotion sliders per sentence, the four parameters under "詳細".
 * @returns 編輯區 JSX。Editor JSX.
 */
export function VoicePeakStyleEditor({ controls, sentences, drafts, onChange, disabled }: VoicePeakStyleEditorProps) {
  const update = (position: number, draft: SegmentDraft) =>
    onChange(drafts.map((current, at) => (at === position ? draft : current)))

  if (sentences.length === 1) {
    return <SegmentEditor controls={controls} draft={drafts[0]} onChange={(draft) => update(0, draft)} disabled={disabled} />
  }
  return (
    <ol className="space-y-2">
      {sentences.map((sentence, position) => {
        const summary = draftSummary(controls, drafts[position])
        return (
          <li key={position}>
            <details className="group rounded-md border" open>
              <summary className="flex cursor-pointer list-none items-start gap-2 px-3 py-2 text-sm [&::-webkit-details-marker]:hidden">
                <ChevronRight className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-90" />
                <span className="flex-1">
                  <span className="mr-1 text-muted-foreground">{position + 1}.</span>
                  {sentence}
                  <span className="block text-xs text-muted-foreground">{summary || '預設的念法'}</span>
                </span>
              </summary>
              <div className="border-t px-3 py-2">
                <SegmentEditor
                  controls={controls}
                  draft={drafts[position]}
                  onChange={(draft) => update(position, draft)}
                  disabled={disabled}
                />
              </div>
            </details>
          </li>
        )
      })}
    </ol>
  )
}

/**
 * 一句的念法：情緒滑桿，加上收在「詳細」裡的四個參數。
 * One sentence's reading: the emotion sliders and the parameters under "詳細".
 * @returns 編輯區 JSX。Editor JSX.
 */
function SegmentEditor({
  controls,
  draft,
  onChange,
  disabled,
}: {
  controls: VoicePeakControls
  draft: SegmentDraft
  onChange: (draft: SegmentDraft) => void
  disabled?: boolean
}) {
  const changed = hasChangedParameters(controls, draft)
  return (
    <div className="space-y-2">
      {controls.emotions.length === 0 && <p className="text-xs text-muted-foreground">這個角色沒有情緒可以調。</p>}
      {controls.emotions.map((emotion) => (
        <Slider
          key={emotion.id}
          label={emotion.label}
          range={controls.emotion_range}
          value={draft.emotions[emotion.id]}
          disabled={disabled}
          onChange={(value) => onChange({ ...draft, emotions: { ...draft.emotions, [emotion.id]: value } })}
        />
      ))}
      {/* key 讓「有改過的參數」從無到有時重新掛載，達到自動展開；使用者自己收合後不會被打開 */}
      <details key={changed ? 'changed' : 'default'} open={changed} className="group">
        <summary className="flex cursor-pointer list-none items-center gap-1 text-xs text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden">
          <ChevronRight className="h-3.5 w-3.5 transition-transform group-open:rotate-90" />
          詳細（{controls.parameters.map((parameter) => parameter.label).join('・')}）
        </summary>
        <div className="mt-2 space-y-2">
          {controls.parameters.map((parameter) => (
            <Slider
              key={parameter.id}
              label={parameter.label}
              range={parameter}
              signed={parameter.min < 0}
              value={draft.parameters[parameter.id]}
              disabled={disabled}
              onChange={(value) => onChange({ ...draft, parameters: { ...draft.parameters, [parameter.id]: value } })}
            />
          ))}
        </div>
      </details>
    </div>
  )
}

/**
 * 一條滑桿：名稱、滑桿、目前的值；不是預設值時名稱加粗。
 * One slider with its label and current value.
 * @returns 滑桿 JSX。Slider JSX.
 */
function Slider({
  label,
  range,
  value,
  onChange,
  disabled,
  signed = false,
}: {
  label: string
  range: StyleRange
  value: number
  onChange: (value: number) => void
  disabled?: boolean
  signed?: boolean
}) {
  const changed = value !== range.default
  return (
    <label className="grid grid-cols-[5.5rem_1fr_3.5rem] items-center gap-2 text-sm">
      <span className={changed ? 'font-semibold' : 'text-muted-foreground'}>{label}</span>
      <input
        type="range"
        min={range.min}
        max={range.max}
        step={range.step}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(Number(event.target.value))}
        className="w-full accent-primary"
        aria-label={label}
      />
      <span className="text-right tabular-nums text-xs">{formatStyleValue(value, range.step, signed)}</span>
    </label>
  )
}
