/**
 * API 錯誤的整理：把 API client 丟出的各種錯誤變成可以直接顯示的訊息。
 * Normalizes errors thrown by the API client into displayable messages.
 */

import type { FailureKind } from '../types/api'

export type { FailureKind }

/** 整理後的 API 錯誤。A normalized API error. */
export interface ApiErrorInfo {
  /** HTTP 狀態碼；網路錯誤等拿不到時為 undefined。HTTP status, if known. */
  status?: number
  /** 後端的 message 原文（或可讀的替代說明）。The backend message verbatim, or a fallback. */
  message: string
  /** 後端的 error_code；不是後端的錯誤格式時為 undefined。The backend error code, if any. */
  errorCode?: string
  /**
   * 後端呼叫的服務失敗時的失敗類型；不是這類失敗、或是這個版本的網頁不認得的類型時為 undefined。
   * The failure kind; undefined for other errors and for a kind this build does not know.
   */
  kind?: FailureKind
  /** 同樣的請求稍後再送有沒有機會成功；後端沒說時為 undefined。Whether trying again can succeed. */
  retryable?: boolean
}

/**
 * 每種失敗類型的下一步，以及請求有沒有可能已經被對方執行（`mayHaveRun`：是的話，失敗之後結果未知）。
 * 兩件事放在同一張表：加一種類型時型別會要求兩個都填。`mayHaveRun` 和後端 `FailureKind.may_have_run` 相同。
 * The next step for each failure kind, and whether the request may have run. One table, so a new kind must
 * fill in both.
 */
const FAILURES: Record<FailureKind, { advice: string; mayHaveRun: boolean }> = {
  unreachable: { advice: '服務連不上：確認它有開著，再試一次。', mayHaveRun: false },
  timeout: { advice: '對方太久沒有回應：稍後再試。', mayHaveRun: true },
  outcome_unknown: { advice: '不確定有沒有完成：請先確認結果，不要直接重做。', mayHaveRun: true },
  rate_limited: { advice: '請求太頻繁：稍等一下再試。', mayHaveRun: false },
  quota: { advice: '額度用完了：稍後再試。', mayHaveRun: false },
  config: { advice: '後端的設定有誤，重試也一樣：請檢查設定。', mayHaveRun: false },
  rejected: { advice: '對方不接受這個請求，重試也一樣。', mayHaveRun: false },
  upstream: { advice: '對方暫時出了問題：稍後再試。', mayHaveRun: true },
}

/**
 * 下一步因服務而異的類型：error_code 的前綴是服務名（`LLM_`、`ANKI_`、`STT_`）。只有 LLM 的模型與金鑰能在
 * 工具設定頁改；Anki 與語音轉文字的設定在後端的環境變數。
 * Advice that depends on the service; the error code's prefix names it.
 */
const SERVICE_ADVICE: Partial<Record<FailureKind, Record<string, string>>> = {
  config: {
    LLM_: '模型的設定有誤，重試也一樣：請到工具設定檢查，或換一個模型。',
    ANKI_: 'Anki 的連線設定有誤，重試也一樣：請檢查後端的 ANKI_CONNECT_URL 與存取憑證。',
    STT_: '語音轉文字的設定有誤，重試也一樣：請檢查後端的 STT 設定。',
  },
  quota: { LLM_: '額度用完了：稍後再試，或到工具設定換一個模型。' },
  unreachable: { ANKI_: '連不上 Anki：請確認電腦版 Anki 已開啟，再試一次。' },
  timeout: { ANKI_: 'Anki 沒有回應：請看電腦版 Anki 是否卡在對話框，再試一次。' },
  outcome_unknown: { ANKI_: '不確定有沒有寫入：請先到 Anki 確認結果，不要直接重做。' },
}

/**
 * 判斷一個值是不是這個版本的網頁認得的失敗類型。後端比網頁新時可能送來沒見過的類型：那就當成沒有類型，
 * 讓呼叫端退回看狀態碼（不認得的類型不能被當成「確定沒有寫入」）。
 * Whether a value is a failure kind this build knows. An unknown one counts as no kind.
 * @param value - 後端給的值。The value from the backend.
 * @returns 是否為認得的失敗類型。Whether it is a known kind.
 */
export function isFailureKind(value: unknown): value is FailureKind {
  return typeof value === 'string' && Object.prototype.hasOwnProperty.call(FAILURES, value)
}

/**
 * 失敗類型對應的下一步；沒有類型時為 null。同一種類型在不同服務的下一步可能不同（設定有誤時要去哪裡改），
 * 有 error_code 就依它的服務前綴挑。
 * The next step for a failure kind, or null without one; the error code picks the service-specific wording.
 * @param kind - 失敗類型。The failure kind.
 * @param errorCode - 後端的 error_code。The backend error code.
 * @returns 給使用者看的一句話。A sentence for the user.
 */
export function failureAdvice(kind: FailureKind | undefined, errorCode?: string): string | null {
  if (!kind) return null
  const byService = SERVICE_ADVICE[kind]
  const prefix = byService && errorCode ? Object.keys(byService).find((key) => errorCode.startsWith(key)) : undefined
  return byService && prefix ? byService[prefix] : FAILURES[kind].advice
}

/**
 * 生成失敗訊息後面的「能不能直接重試」：後端說了認得的失敗類型時不加（下一步由 `failureAdvice` 給）；
 * 後端明說再試也沒用時（例如內容被模型拒絕）請使用者改輸入；其他情況可以直接重試。
 * The retry hint appended to a failed generation's message: none when a known kind gives the next step, "change
 * the input" when the backend says retrying cannot help, "retry" otherwise.
 * @param error - 草稿的失敗原因。The draft's failure.
 * @returns 接在訊息後面的括號說明，或空字串。The parenthesised hint, or an empty string.
 */
export function generationRetryHint(error: { kind?: unknown; retryable?: unknown } | null | undefined): string {
  if (isFailureKind(error?.kind)) return ''
  if (error?.retryable === false) return '（直接重試多半也一樣，請改了輸入再試）'
  return '（可以直接重試，或改了輸入再試）'
}

/** FastAPI 欄位驗證錯誤的一項。One FastAPI validation error item. */
interface ValidationItem {
  loc?: unknown[]
  msg?: string
}

/**
 * 把 API client 丟出的錯誤整理成 `ApiErrorInfo`：狀態碼與訊息；後端錯誤另有 error_code、失敗類型與
 * retryable（這個版本的網頁不認得的失敗類型當成沒有）。
 * 後端錯誤（`{error_code, message}`，攔截器附上 `status`；Blob 回應也已由攔截器先解析）原樣取 message；
 * FastAPI 的欄位驗證錯誤（`{detail}`）把每一項的欄位與訊息接起來；其他情況用 axios 的訊息。
 *
 * Normalizes an error thrown by the API client: backend errors keep their
 * `message` verbatim; FastAPI validation errors (`{detail}`) are joined as
 * `field: msg`; anything else falls back to the axios message.
 *
 * @param error - 捕捉到的錯誤。The caught error.
 * @returns 整理後的錯誤。The normalized error.
 */
export function describeApiError(error: unknown): ApiErrorInfo {
  if (typeof error !== 'object' || error === null) {
    return { message: String(error) }
  }
  const err = error as {
    error_code?: string
    message?: string
    status?: number
    kind?: unknown
    retryable?: unknown
    response?: { status?: number; data?: { detail?: unknown } }
  }
  if (err.error_code) {
    return {
      status: err.status,
      message: err.message || err.error_code,
      errorCode: err.error_code,
      kind: isFailureKind(err.kind) ? err.kind : undefined,
      retryable: typeof err.retryable === 'boolean' ? err.retryable : undefined,
    }
  }
  if (!err.response) {
    // 沒有回應：請求可能根本沒送到，也可能已送到但回應途中斷線
    return { message: `連不到後端（網路或代理中斷）：${err.message || '沒有回應'}` }
  }
  const status = err.response.status
  const detail = err.response.data?.detail
  if (typeof detail === 'string' && detail) {
    return { status, message: detail }
  }
  if (Array.isArray(detail)) {
    const parts = (detail as ValidationItem[])
      .map((item) => {
        const field = Array.isArray(item.loc) ? item.loc.filter((part) => part !== 'body').join('.') : ''
        const msg = item.msg ?? ''
        return field && msg ? `${field}: ${msg}` : msg
      })
      .filter(Boolean)
    if (parts.length > 0) {
      return { status, message: parts.join('；') }
    }
  }
  // 沒有後端錯誤格式（例如代理回的 HTML 502/504）
  return { status, message: `後端或代理回應 HTTP ${status ?? '?'}：${err.message || '沒有錯誤說明'}` }
}

/**
 * 是否為後端的業務錯誤（`{error_code, message}`）；其他錯誤（網路、代理、程式例外）值得留在
 * console 供除錯。
 * Whether the error is a backend business error; anything else (network,
 * proxy, a JS exception) is worth logging to the console.
 * @param error - 捕捉到的錯誤。The caught error.
 * @returns 是否為業務錯誤。Whether it is a business error.
 */
export function isBackendError(error: unknown): boolean {
  return typeof error === 'object' && error !== null && 'error_code' in error
}

/**
 * 寫入失敗時的標題。只有 4xx（請求被拒）能確定沒有寫入；其餘——沒有回應、5xx、閘道逾時——
 * 寫入都可能已經發生，一律說結果未知（後端的 503 有「寫入前就讀不到資料庫」與「寫入時異常」
 * 兩種，共用同一個 error_code，所以措辭不斷言寫入已發生）。
 *
 * 後端有說失敗類型時以它為準：連不上、設定有誤、額度用完、被限速、被拒絕，請求都沒有被執行，所以確定
 * 沒有寫入；逾時、對方出錯、送出後中斷才是結果未知。
 *
 * Title for a failed write. Only a 4xx means nothing was written; any other
 * failure may have committed, so it is reported as unknown. A failure kind from
 * the backend decides instead when there is one.
 *
 * @param status - HTTP 狀態碼；沒有回應時為 undefined。HTTP status, if any.
 * @param action - 動作名稱，例如「儲存」。Action name.
 * @param kind - 後端給的失敗類型。The failure kind from the backend.
 * @returns 標題。The title.
 */
export function failureTitle(status: number | undefined, action: string, kind?: FailureKind): string {
  const rejected = kind ? !FAILURES[kind].mayHaveRun : status !== undefined && status >= 400 && status < 500
  return rejected ? `無法${action}` : `${action}未完成或結果未知，請重新整理查看`
}

/**
 * 查詢的重試條件：只重試一次，而且只在可能是暫時性的錯誤（沒有回應或 5xx）時；4xx 是確定的
 * 結果（找不到、搜尋語法錯誤），重試只會延後顯示錯誤。後端明說再試也沒用（設定有誤、額度用完…）時不重試：
 * 這些失敗再送一次也一樣，重試只會延後顯示錯誤。
 *
 * Query retry rule: one retry, only for possibly transient failures, and never
 * when the backend says trying again cannot help.
 *
 * @param failureCount - 已失敗的次數。Failures so far.
 * @param error - 這次的錯誤。The error.
 * @returns 是否重試。Whether to retry.
 */
export function retryTransient(failureCount: number, error: unknown): boolean {
  const { status, retryable } = describeApiError(error)
  if (retryable === false) return false
  return failureCount < 1 && (status === undefined || status >= 500)
}

/**
 * 把錯誤回應的 body 讀成物件：以 `responseType: 'blob'` 下載時，錯誤回應的 body 也是 Blob，
 * 要先讀出 JSON 才拿得到後端的 `{error_code, message}`。不是 JSON 的 Blob（例如代理回的
 * HTML）原樣傳回。
 *
 * Reads an error body; with `responseType: 'blob'` the backend's JSON error
 * arrives as a Blob and must be parsed first.
 *
 * @param data - axios 錯誤回應的 `data`。The error response body.
 * @returns 解析後的物件，或原本的值。The parsed body, or the input.
 */
export async function readErrorBody(data: unknown): Promise<unknown> {
  if (typeof Blob === 'undefined' || !(data instanceof Blob) || !data.type.includes('json')) {
    return data
  }
  try {
    return JSON.parse(await data.text())
  } catch {
    // 宣稱是 JSON 卻解析不了：保留原 Blob，呼叫端會退回 HTTP 狀態碼的說明
    return data
  }
}
