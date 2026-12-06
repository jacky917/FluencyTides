import { describe, expect, it } from 'vitest'
import {
  DEFAULT_BGM_PREFS,
  bgmMapTitle,
  bgmTooltip,
  bgmTrackTitle,
  bgmTracks,
  canPlayBgm,
  entryTrack,
  lineTrack,
  nodeTrack,
  sanitizeBgmPrefs,
} from './storyBgm'
import type { StoryBgmMap, StoryLineBgm } from '../types/story'

const BGM02: StoryLineBgm = { code: 'BGM02', ord: 0, titles: { 'ja-JP': '気の合う仲間たち', 'zh-Hant': '意氣相投的朋友們' }, gallery_no: 4 }
const JA_ONLY: StoryLineBgm = { code: 'BGM05', ord: 1, titles: { 'ja-JP': '朝の陽気' }, gallery_no: null }
const ZH_ONLY: StoryLineBgm = { code: 'BGM07', ord: 0, titles: { 'zh-Hant': '夜晚' }, gallery_no: null }
const UNTITLED: StoryLineBgm = { code: 'BGM51', ord: 1, titles: {}, gallery_no: null }

describe('storyBgm', () => {
  it('曲名跟著台詞語言，退回規則同說話者，最後退回代號', () => {
    expect(bgmTrackTitle(BGM02, 'zh-Hant')).toBe('意氣相投的朋友們')
    expect(bgmTrackTitle(BGM02, 'ja-JP')).toBe('気の合う仲間たち')
    expect(bgmTrackTitle(BGM02, 'both')).toBe('気の合う仲間たち')
    expect(bgmTrackTitle(JA_ONLY, 'zh-Hant')).toBe('朝の陽気')
    expect(bgmTrackTitle(ZH_ONLY, 'ja-JP')).toBe('夜晚')
    expect(bgmTrackTitle(UNTITLED, 'zh-Hant')).toBe('BGM51')
    expect(bgmTrackTitle({ ...UNTITLED, titles: { 'ja-JP': '' } }, 'both')).toBe('BGM51')
  })

  it('曲目依 ord 排列，不改動原陣列', () => {
    const bgm = [UNTITLED, BGM02]
    expect(bgmTracks({ bgm }).map((t) => t.code)).toEqual(['BGM02', 'BGM51'])
    expect(bgm[0]).toBe(UNTITLED)
    expect(bgmTracks({ bgm: [] })).toEqual([])
  })

  it('提示框：每首一行，加上判定方式與切換提示；沒有 BGM 時是空字串', () => {
    expect(bgmTooltip({ bgm: [UNTITLED, BGM02], bgm_detect: '實測', bgm_may_change: true })).toBe(
      'BGM BGM02（鑑賞 No.4）：気の合う仲間たち / 意氣相投的朋友們\nBGM BGM51\n判定：逐句驗證確認\n這句播放中 BGM 會切換',
    )
    expect(bgmTooltip({ bgm: [JA_ONLY], bgm_detect: 'X', bgm_may_change: false })).toBe('BGM BGM05：朝の陽気\n判定：X')
    expect(bgmTooltip({ bgm: [BGM02], bgm_detect: null, bgm_may_change: false })).toBe(
      'BGM BGM02（鑑賞 No.4）：気の合う仲間たち / 意氣相投的朋友們',
    )
    expect(bgmTooltip({ bgm: [], bgm_detect: '實測', bgm_may_change: false })).toBe('')
  })

  it('播放鍵只在 capabilities.bgm 為 true 時顯示', () => {
    expect(canPlayBgm({ bgm: true })).toBe(true)
    expect(canPlayBgm({ bgm: false })).toBe(false)
    expect(canPlayBgm({} as { bgm: boolean })).toBe(false)
  })
})

describe('BGM 設定（pref_story_bgm）', () => {
  it('預設開啟、50%；壞資料用預設值，音量夾在 0～1', () => {
    expect(sanitizeBgmPrefs(null)).toEqual({ enabled: true, volume: 0.5 })
    expect(sanitizeBgmPrefs('x')).toEqual(DEFAULT_BGM_PREFS)
    expect(sanitizeBgmPrefs({ enabled: false })).toEqual({ enabled: false, volume: 0.5 })
    expect(sanitizeBgmPrefs({ enabled: 'no', volume: 3 })).toEqual({ enabled: true, volume: 1 })
    expect(sanitizeBgmPrefs({ volume: Number.NaN })).toEqual({ enabled: true, volume: 0.5 })
  })
})

describe('什麼時候播哪首（照遊戲原版）', () => {
  const MAP: StoryBgmMap = {
    build_id: 2,
    entry: 'BGM51',
    nodes: { a: 'BGM02', silent: null },
    tracks: {
      BGM02: { code: 'BGM02', titles: { 'ja-JP': '気の合う仲間たち', 'zh-Hant': '意氣相投的朋友們' }, gallery_no: 4, loop: null },
      BGM51: { code: 'BGM51', titles: {}, gallery_no: null, loop: null },
    },
  }

  it('進頁面：網址節點有對應播它的，否則播標題畫面 BGM', () => {
    expect(entryTrack(MAP, null)).toBe('BGM51')
    expect(entryTrack(MAP, 'merge')).toBe('BGM51')
    expect(entryTrack(MAP, 'a')).toBe('BGM02')
    expect(entryTrack(MAP, 'silent')).toBeNull()
  })

  it('選節點：有台詞的換曲（null＝靜音），沒有台詞或取消選取沿用', () => {
    expect(nodeTrack(MAP, 'a')).toBe('BGM02')
    expect(nodeTrack(MAP, 'silent')).toBeNull()
    expect(nodeTrack(MAP, 'merge')).toBeUndefined()
    expect(nodeTrack(MAP, null)).toBeUndefined()
    expect(nodeTrack(MAP, 'toString')).toBeUndefined()
  })

  it('選台詞：ord 0 那首；沒有 BGM 靜音；選項列沒有 BGM 沿用', () => {
    expect(lineTrack({ kind: 'line', bgm: [{ ...BGM02, ord: 1 }, { ...JA_ONLY, ord: 0 }] })).toBe('BGM05')
    expect(lineTrack({ kind: 'line', bgm: [] })).toBeNull()
    expect(lineTrack({ kind: 'bgv', bgm: [] })).toBeNull()
    expect(lineTrack({ kind: 'choice', bgm: [] })).toBeUndefined()
    expect(lineTrack({ kind: 'choice', bgm: [BGM02] })).toBe('BGM02')
  })

  it('曲名：照語言；沒有曲名的標題畫面 BGM 顯示「標題畫面」，其他顯示代號', () => {
    expect(bgmMapTitle(MAP, 'BGM02', 'zh-Hant')).toBe('意氣相投的朋友們')
    expect(bgmMapTitle(MAP, 'BGM02', 'both')).toBe('気の合う仲間たち')
    expect(bgmMapTitle(MAP, 'BGM51', 'both')).toBe('標題畫面')
    expect(bgmMapTitle(MAP, 'BGM99', 'both')).toBe('BGM99')
    expect(bgmMapTitle(undefined, 'BGM02', 'both')).toBe('BGM02')
  })
})
