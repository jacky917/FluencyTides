import { describe, expect, it } from 'vitest'
import {
  describeApiError,
  failureAdvice,
  failureTitle,
  generationRetryHint,
  isBackendError,
  isFailureKind,
  readErrorBody,
  retryTransient,
} from './apiError'

describe('describeApiError', () => {
  it('keeps the backend message verbatim with its status', () => {
    const error = { error_code: 'INVALID_ROUTE', message: "模型 'x' 不在端點 'yinli' 的白名單", status: 422 }
    expect(describeApiError(error)).toEqual({
      status: 422,
      message: "模型 'x' 不在端點 'yinli' 的白名單",
      errorCode: 'INVALID_ROUTE',
    })
    expect(isBackendError(error)).toBe(true)
  })

  it('joins FastAPI validation errors by field', () => {
    const error = {
      message: 'Request failed with status code 422',
      response: {
        status: 422,
        data: { detail: [{ loc: ['body', 'endpoint'], msg: 'too short' }, { loc: ['body', 'model'], msg: 'missing' }] },
      },
    }
    expect(describeApiError(error)).toEqual({ status: 422, message: 'endpoint: too short；model: missing' })
    expect(isBackendError(error)).toBe(false)
  })

  it('falls back when the validation detail is empty', () => {
    const error = { message: 'Request failed with status code 422', response: { status: 422, data: { detail: [] } } }
    expect(describeApiError(error).message).toContain('HTTP 422')
  })

  it('describes a proxy error without a backend body', () => {
    const error = { message: 'Request failed with status code 504', response: { status: 504, data: '<html>' } }
    expect(describeApiError(error)).toEqual({
      status: 504,
      message: '後端或代理回應 HTTP 504：Request failed with status code 504',
    })
  })

  it('reports a missing response as unreachable, without a status', () => {
    expect(describeApiError({ message: 'Network Error' })).toEqual({
      message: '連不到後端（網路或代理中斷）：Network Error',
    })
    expect(describeApiError(null).message).toBe('null')
  })
})

describe('failureTitle', () => {
  it('only claims nothing was written for a 4xx', () => {
    expect(failureTitle(404, '儲存')).toBe('無法儲存')
    expect(failureTitle(422, '儲存')).toBe('無法儲存')
  })

  it.each([503, 500, 502, 504, undefined])('treats %s as an unknown outcome', (status) => {
    expect(failureTitle(status, '恢復預設')).toBe('恢復預設未完成或結果未知，請重新整理查看')
  })
})

describe('retryTransient', () => {
  it('retries once, only without a response or on a 5xx', () => {
    expect(retryTransient(0, { message: 'Network Error' })).toBe(true)
    expect(retryTransient(0, { error_code: 'X', message: 'm', status: 502 })).toBe(true)
    expect(retryTransient(1, { error_code: 'X', message: 'm', status: 502 })).toBe(false)
    expect(retryTransient(0, { error_code: 'CARD_NOT_FOUND', message: 'm', status: 404 })).toBe(false)
    expect(retryTransient(0, { error_code: 'INVALID_ANKI_SEARCH', message: 'm', status: 400 })).toBe(false)
  })
})

describe('readErrorBody', () => {
  it('parses a JSON error delivered as a Blob', async () => {
    const blob = new Blob([JSON.stringify({ error_code: 'MEDIA_FILE_NOT_FOUND', message: '沒有 x.mp3' })], {
      type: 'application/json',
    })
    expect(await readErrorBody(blob)).toEqual({ error_code: 'MEDIA_FILE_NOT_FOUND', message: '沒有 x.mp3' })
  })

  it('keeps non-JSON bodies as they are', async () => {
    const html = new Blob(['<html>502</html>'], { type: 'text/html' })
    const broken = new Blob(['{not json'], { type: 'application/json' })
    expect(await readErrorBody(html)).toBe(html)
    expect(await readErrorBody(broken)).toBe(broken)
    expect(await readErrorBody({ detail: 'x' })).toEqual({ detail: 'x' })
  })
})

describe('failure kinds from the backend', () => {
  const failed = (kind: string | null, retryable: boolean | null, status = 502) => ({
    error_code: 'LLM_X', message: 'm', status, kind, retryable,
  })

  it('carries the kind and whether retrying can help', () => {
    expect(describeApiError(failed('config', false))).toEqual({
      status: 502, message: 'm', errorCode: 'LLM_X', kind: 'config', retryable: false,
    })
    // 業務錯誤兩個欄位都是 null：整理後就是沒有
    const info = describeApiError(failed(null, null, 409))
    expect(info.kind).toBeUndefined()
    expect(info.retryable).toBeUndefined()
  })

  it('does not retry a query when the backend says retrying cannot help', () => {
    // 後端自己已經重試到放棄；設定有誤、額度用完再查一次只是多等
    expect(retryTransient(0, failed('config', false))).toBe(false)
    expect(retryTransient(0, failed('quota', false))).toBe(false)
    expect(retryTransient(0, failed('outcome_unknown', false))).toBe(false)
    expect(retryTransient(0, failed('unreachable', true))).toBe(true)
    expect(retryTransient(1, failed('unreachable', true))).toBe(false)
    // 沒說能不能再試：照舊看狀態碼
    expect(retryTransient(0, failed(null, null))).toBe(true)
  })

  it.each(['unreachable', 'config', 'quota', 'rate_limited', 'rejected'] as const)(
    'knows nothing was written after %s, even with a 5xx',
    (kind) => {
      expect(failureTitle(502, '儲存', kind)).toBe('無法儲存')
    },
  )

  it.each(['timeout', 'upstream', 'outcome_unknown'] as const)('treats %s as an unknown outcome', (kind) => {
    expect(failureTitle(502, '儲存', kind)).toBe('儲存未完成或結果未知，請重新整理查看')
  })

  const kinds = ['unreachable', 'timeout', 'outcome_unknown', 'rate_limited', 'quota', 'config', 'rejected', 'upstream'] as const

  it('gives a next step for every kind and none without a kind', () => {
    for (const kind of kinds) {
      expect(isFailureKind(kind)).toBe(true)
      expect(failureAdvice(kind)).toBeTruthy()
    }
    expect(failureAdvice('outcome_unknown')).toContain('不要直接重做')
    expect(failureAdvice(undefined)).toBeNull()
    expect(failureAdvice(undefined, 'LLM_CONFIG')).toBeNull()
  })

  it('sends the user to the place where that service is configured', () => {
    // 只有 LLM 的模型與金鑰在工具設定頁；Anki、語音轉文字的設定在後端
    expect(failureAdvice('config', 'LLM_CONFIG')).toContain('工具設定')
    expect(failureAdvice('config', 'ANKI_CONFIG')).toContain('ANKI_CONNECT_URL')
    expect(failureAdvice('config', 'ANKI_CONFIG')).not.toContain('工具設定')
    expect(failureAdvice('config', 'STT_CONFIG')).toContain('語音轉文字')
    expect(failureAdvice('config')).not.toContain('工具設定')
    expect(failureAdvice('quota', 'LLM_QUOTA')).toContain('換一個模型')
    expect(failureAdvice('quota', 'STT_QUOTA')).not.toContain('模型')
    expect(failureAdvice('unreachable', 'ANKI_UNREACHABLE')).toContain('電腦版 Anki')
    expect(failureAdvice('outcome_unknown', 'ANKI_OUTCOME_UNKNOWN')).toContain('先到 Anki 確認')
    // 沒有服務別說法的類型：用通用的
    expect(failureAdvice('upstream', 'ANKI_UPSTREAM')).toBe(failureAdvice('upstream'))
  })

  it('treats a kind this build does not know as no kind', () => {
    // 後端比網頁新：不認得的類型不能被當成「確定沒有寫入」，退回看狀態碼
    for (const unknown of ['brand_new_kind', 'toString', 'constructor', '', 5, null, undefined]) {
      expect(isFailureKind(unknown)).toBe(false)
    }
    const info = describeApiError(failed('brand_new_kind', true))
    expect(info.kind).toBeUndefined()
    expect(failureTitle(info.status, '儲存', info.kind)).toBe('儲存未完成或結果未知，請重新整理查看')
    expect(describeApiError({ ...failed('config', false), retryable: 'no' }).retryable).toBeUndefined()
  })

  it('says whether a failed generation can simply be retried', () => {
    // 認得的類型：下一步由 failureAdvice 給，不另外加
    expect(generationRetryHint({ kind: 'config', retryable: false })).toBe('')
    // 內容被拒之類：沒有類型，但後端說再試也沒用
    expect(generationRetryHint({ kind: null, retryable: false })).toContain('請改了輸入再試')
    expect(generationRetryHint({ kind: null, retryable: false })).not.toContain('可以直接重試')
    expect(generationRetryHint({ kind: null, retryable: null })).toContain('可以直接重試')
    expect(generationRetryHint({ kind: 'brand_new_kind', retryable: true })).toContain('可以直接重試')
    expect(generationRetryHint(null)).toContain('可以直接重試')
  })
})
