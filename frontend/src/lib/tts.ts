import { describeApiError } from './apiError'
import type { TtsClip, VoicePeakControls, VoicePeakSegment, VoicePeakStyle } from '../types/api'

/**
 * 生成好的 AI 語音存進卡片時，`add_audio` 的參數：位置照卡面連結（後端用同一套規則找要念的那一筆），
 * 說話者與頭像照生成結果（角色名、以角色名命名的內建頭像）。
 * The `add_audio` parameters that save a synthesized clip.
 * @param fieldName - 音檔要寫進的欄位（卡面連結上的）。The audio field from the link.
 * @param index - 卡面連結上的位置（`none`、`last`、數字或語言碼）。The slot from the link.
 * @param clip - 生成結果。The synthesized clip.
 * @returns 參數。The parameters.
 */
export function ttsSaveParams(fieldName: string, index: string, clip: TtsClip): Record<string, unknown> {
  return { field_name: fieldName, index, audio: clip.filename, speaker: clip.speaker, avatar: clip.avatar }
}

/**
 * AI 語音的錯誤說明。前端自己的逾時（`ECONNABORTED`）不是「連不到後端」：請求已經送到，語音服務多半還在排隊，
 * 馬上再按只會多排一次。
 * Describes an AI voice error; a client-side timeout means the service is probably still queueing.
 * @param error - 捕捉到的錯誤。The caught error.
 * @returns 給使用者看的訊息。The message.
 */
export function describeTtsError(error: unknown): string {
  if (typeof error === 'object' && error !== null && (error as { code?: string }).code === 'ECONNABORTED') {
    return '等太久了，語音服務可能還在排隊；請過一兩分鐘再按「生成」。'
  }
  return describeApiError(error).message
}

/**
 * 是不是「試聽檔已經不在暫存區」（超過一天，或後端重新部署過）：這時要重新生成，不是重新上傳。
 * Whether the staged clip is gone, so the clip has to be generated again.
 * @param error - 捕捉到的錯誤。The caught error.
 * @returns 是否過期。Whether it expired.
 */
export function isExpiredClip(error: unknown): boolean {
  if (typeof error !== 'object' || error === null) return false
  const { error_code: code, status } = error as { error_code?: string; status?: number }
  return code === 'MEDIA_UPLOAD_EXPIRED' || code === 'MEDIA_FILE_NOT_FOUND' || (code === undefined && status === 404)
}

/** 編輯中的一句念法：每個情緒與每個參數都有值（沒調的就是預設）。One sentence's reading while being edited. */
export interface SegmentDraft {
  emotions: Record<string, number>
  parameters: Record<string, number>
}

/**
 * 一句的預設念法：情緒都是 0（範圍的預設），參數都是各自的預設值。
 * The default reading of one sentence.
 * @param controls - 角色的念法控制項。The voice's controls.
 * @returns 預設的念法。The default draft.
 */
export function defaultDraft(controls: VoicePeakControls): SegmentDraft {
  return {
    emotions: Object.fromEntries(controls.emotions.map((emotion) => [emotion.id, controls.emotion_range.default])),
    parameters: Object.fromEntries(controls.parameters.map((parameter) => [parameter.id, parameter.display.default])),
  }
}

/**
 * 把念法（AI 推薦的、或還沒有）展開成每句一個的編輯狀態；沒提到的情緒與參數用預設，多出來的句子忽略。
 * Expands a style (or none) into one draft per sentence; anything not given is the default.
 * @param controls - 角色的念法控制項。The voice's controls.
 * @param count - 句數。The number of sentences.
 * @param style - 念法（`{kind, segments}`）；省略時全部預設。The style, or none.
 * @returns 每句一個編輯狀態。One draft per sentence.
 */
export function draftsFromStyle(controls: VoicePeakControls, count: number, style?: Record<string, unknown>): SegmentDraft[] {
  const segments = Array.isArray(style?.segments) ? (style.segments as Partial<VoicePeakSegment>[]) : []
  return Array.from({ length: count }, (_, position) => {
    const draft = defaultDraft(controls)
    const segment = segments[position]
    if (!segment || typeof segment !== 'object') return draft
    for (const id of Object.keys(draft.emotions)) {
      const value = segment.emotions?.[id]
      if (typeof value === 'number') draft.emotions[id] = value
    }
    for (const id of Object.keys(draft.parameters)) {
      const value = (segment as Record<string, unknown>)[id]
      if (typeof value === 'number') draft.parameters[id] = value
    }
    return draft
  })
}

/**
 * 這句是不是有參數不是預設值（「詳細」要不要自動展開）。
 * Whether any parameter of the draft differs from its default.
 * @param controls - 角色的念法控制項。The voice's controls.
 * @param draft - 一句的念法。One draft.
 * @returns 有沒有改過參數。Whether a parameter was changed.
 */
export function hasChangedParameters(controls: VoicePeakControls, draft: SegmentDraft): boolean {
  return controls.parameters.some((parameter) => draft.parameters[parameter.id] !== parameter.display.default)
}

/**
 * 這句是不是完全預設（沒有情緒、參數都是預設）。
 * Whether the draft reads the default way.
 * @param controls - 角色的念法控制項。The voice's controls.
 * @param draft - 一句的念法。One draft.
 * @returns 是否全部預設。Whether everything is the default.
 */
export function isDefaultDraft(controls: VoicePeakControls, draft: SegmentDraft): boolean {
  return (
    controls.emotions.every((emotion) => draft.emotions[emotion.id] === controls.emotion_range.default) &&
    !hasChangedParameters(controls, draft)
  )
}

/**
 * 依刻度顯示數值（刻度 0.05 顯示兩位小數、1 顯示整數）；以 0 為預設的參數（-100～+100 的顯示刻度）帶正負號，
 * 0 顯示「±0」。
 * Formats a value to the precision of its step; signed values show their sign, and zero as "±0".
 * @param value - 數值。The value.
 * @param step - 刻度。The step.
 * @param signed - 是否帶正負號。Whether to show the sign.
 * @returns 顯示用的文字。The text.
 */
export function formatStyleValue(value: number, step: number, signed = false): string {
  const decimals = Math.max(0, (String(step).split('.')[1] ?? '').length)
  const text = value.toFixed(decimals)
  if (!signed) return text
  if (Number(text) === 0) return '±0'
  return value > 0 ? `+${text}` : text
}

/**
 * 一句念法的摘要（多句時收合的列上顯示），例如「ツッコミ 0.60、話速 1.10」；全部預設時是空字串。
 * A short summary of the non-default values of one draft.
 * @param controls - 角色的念法控制項。The voice's controls.
 * @param draft - 一句的念法。One draft.
 * @returns 摘要。The summary.
 */
export function draftSummary(controls: VoicePeakControls, draft: SegmentDraft): string {
  const range = controls.emotion_range
  const feelings = controls.emotions
    .filter((emotion) => draft.emotions[emotion.id] !== range.default)
    .map((emotion) => `${emotion.label} ${formatStyleValue(draft.emotions[emotion.id], range.step)}`)
  const changed = controls.parameters
    .filter((parameter) => draft.parameters[parameter.id] !== parameter.display.default)
    .map((parameter) =>
      `${parameter.label} ${formatStyleValue(draft.parameters[parameter.id], parameter.display.step, true)}`)
  return [...feelings, ...changed].join('、')
}

/**
 * 生成時要送的 `style`：全部預設時是 null（不帶念法）；否則每句只列不是 0 的情緒與不是預設的參數。
 * The `style` to send with the synthesis, or null when every sentence reads the default way.
 * @param controls - 角色的念法控制項。The voice's controls.
 * @param drafts - 每句的念法。One draft per sentence.
 * @returns 念法或 null。The style, or null.
 */
export function voicePeakStyleBody(controls: VoicePeakControls, drafts: SegmentDraft[]): VoicePeakStyle | null {
  if (drafts.every((draft) => isDefaultDraft(controls, draft))) return null
  return {
    kind: 'voicepeak',
    segments: drafts.map((draft) => {
      const segment: Record<string, unknown> = {
        emotions: Object.fromEntries(
          Object.entries(draft.emotions).filter(([, value]) => value !== controls.emotion_range.default),
        ),
      }
      for (const parameter of controls.parameters) {
        const value = draft.parameters[parameter.id]
        if (value !== parameter.display.default) segment[parameter.id] = value
      }
      return segment as unknown as VoicePeakSegment
    }),
  }
}
