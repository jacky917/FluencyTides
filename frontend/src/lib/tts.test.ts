import { describe, expect, it } from 'vitest'
import { describeTtsError, isExpiredClip, ttsSaveParams } from './tts'

const clip = { filename: 'web_audio_20261202_000000_abcdef.mp3', kind: 'audio' as const, size: 100, speaker: '弦巻マキ', avatar: '弦巻マキ.jpg' }

describe('ttsSaveParams', () => {
  it('saves at the position the card link names, with the voice as the speaker', () => {
    expect(ttsSaveParams('References_JA', '0', clip)).toEqual({
      field_name: 'References_JA', index: '0', audio: clip.filename, speaker: '弦巻マキ', avatar: '弦巻マキ.jpg',
    })
  })

  it('keeps the expression card index as the link wrote it', () => {
    expect(ttsSaveParams('Answer_Audios', 'none', { ...clip, avatar: '' })).toMatchObject({ index: 'none', avatar: '' })
  })
})

describe('describeTtsError', () => {
  it('says the service is probably still queueing when the browser gave up waiting', () => {
    expect(describeTtsError({ code: 'ECONNABORTED', message: 'timeout of 700000ms exceeded' })).toContain('排隊')
  })

  it("shows the backend's message otherwise", () => {
    expect(describeTtsError({ error_code: 'TTS_UNREACHABLE', message: '連不上語音服務（VOICEPEAK），可能沒開機', status: 503 }))
      .toBe('連不上語音服務（VOICEPEAK），可能沒開機')
  })
})

describe('isExpiredClip', () => {
  it.each([
    [{ error_code: 'MEDIA_UPLOAD_EXPIRED', status: 410 }, true],
    [{ error_code: 'MEDIA_FILE_NOT_FOUND', status: 404 }, true],
    [{ error_code: 'JSON_ITEM_CHANGED', status: 409 }, false],
    [{ message: 'Network Error' }, false],
    [null, false],
  ])('%o → %s', (error, expected) => {
    expect(isExpiredClip(error)).toBe(expected)
  })
})
