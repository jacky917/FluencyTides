import { describeApiError } from './apiError'
import type { TtsClip } from '../types/api'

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
