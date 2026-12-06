import { describe, expect, it } from 'vitest'
import {
  defaultDraft, describeTtsError, draftSummary, draftsFromStyle, formatStyleValue, hasChangedParameters, isDefaultDraft,
  isExpiredClip, ttsSaveParams, voicePeakStyleBody,
} from './tts'
import type { VoicePeakControls } from '../types/api'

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

const SHOWN = { min: -100, max: 100, default: 0, step: 1 }

const controls: VoicePeakControls = {
  emotions: [{ id: 'tsukkomi', label: 'ツッコミ' }, { id: 'happy', label: '喜び' }],
  emotion_range: { min: 0, max: 1, default: 0, step: 0.05 },
  // 參數值用後端給的 display 刻度（-100～+100、0 是預設）；min、max、default、step 是引擎值，前端不用。
  parameters: [
    { id: 'speed', label: '話速', min: 0.5, max: 2, default: 1, step: 0.05, display: SHOWN },
    { id: 'pitch', label: 'ピッチ', min: -300, max: 300, default: 0, step: 10, display: SHOWN },
    { id: 'pause', label: 'ポーズ', min: 0.5, max: 2, default: 1, step: 0.05, display: SHOWN },
    { id: 'volume', label: '音量', min: 0, max: 2, default: 1, step: 0.05, display: SHOWN },
  ],
}

describe('reading-style drafts', () => {
  it('starts every sentence at the defaults', () => {
    const drafts = draftsFromStyle(controls, 2)
    expect(drafts).toEqual([defaultDraft(controls), defaultDraft(controls)])
    expect(drafts[0]).toEqual({ emotions: { tsukkomi: 0, happy: 0 }, parameters: { speed: 0, pitch: 0, pause: 0, volume: 0 } })
    expect(voicePeakStyleBody(controls, drafts)).toBeNull()
  })

  it('fills a recommendation in, keeping the defaults for what it leaves out', () => {
    const drafts = draftsFromStyle(controls, 3, {
      kind: 'voicepeak',
      segments: [{ emotions: { tsukkomi: 0.65 }, speed: 10, pitch: 6.66666667, pause: 0, volume: 0 }, { emotions: {} }],
    })
    expect(drafts[0]).toEqual({ emotions: { tsukkomi: 0.65, happy: 0 }, parameters: { speed: 10, pitch: 6.66666667, pause: 0, volume: 0 } })
    expect(isDefaultDraft(controls, drafts[1])).toBe(true)
    expect(isDefaultDraft(controls, drafts[2])).toBe(true)
    expect(hasChangedParameters(controls, drafts[0])).toBe(true)
  })

  it('sends only what differs from the defaults', () => {
    const drafts = draftsFromStyle(controls, 2)
    drafts[1].emotions.happy = 0.4
    drafts[1].parameters.pitch = -30
    expect(voicePeakStyleBody(controls, drafts)).toEqual({
      kind: 'voicepeak',
      segments: [{ emotions: {} }, { emotions: { happy: 0.4 }, pitch: -30 }],
    })
  })

  it("summarizes a sentence in the engine's own words", () => {
    const [draft] = draftsFromStyle(controls, 1, {
      segments: [{ emotions: { tsukkomi: 0.6, happy: 0 }, speed: -10, pitch: 6.66666667, pause: 0.3 }],
    })
    // 參數一律帶正負號的整數；不到 0.5 的小數算 ±0。
    expect(draftSummary(controls, draft)).toBe('ツッコミ 0.60、話速 -10、ピッチ +7、ポーズ ±0')
    expect(draftSummary(controls, defaultDraft(controls))).toBe('')
  })

  it('formats values to their step', () => {
    expect(formatStyleValue(0.6, 0.05)).toBe('0.60')
    expect(formatStyleValue(-20, 1, true)).toBe('-20')
    expect(formatStyleValue(20, 1, true)).toBe('+20')
    expect(formatStyleValue(0, 1, true)).toBe('±0')
    expect(formatStyleValue(-0.3, 1, true)).toBe('±0')
    expect(formatStyleValue(6.66666667, 1, true)).toBe('+7')
  })
})
