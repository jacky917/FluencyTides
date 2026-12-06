/**
 * 劇情流程圖的聲音設定（語音、BGM、自動播放）：存在 localStorage，流程圖頁與偏好設定頁共用，同一分頁與其他分頁
 * 都即時同步（`useLocalStorage`）。讀到的值一律先整理過，壞資料退回預設值。
 * The story flowchart's sound settings, shared by the flowchart and the
 * preferences page and kept in sync through localStorage.
 */

import { useCallback } from 'react'
import { AUTO_PREFS_KEY, DEFAULT_AUTO_PREFS, DEFAULT_VOICE_PREFS, VOICE_PREFS_KEY, sanitizeAutoPrefs, sanitizeVoicePrefs, type AutoPrefs, type VoicePrefs } from '../lib/storyAudio'
import { BGM_PREFS_KEY, DEFAULT_BGM_PREFS, sanitizeBgmPrefs, type BgmPrefs } from '../lib/storyBgm'
import { useLocalStorage } from './useStoredState'

/** 設定值與「改部分欄位」的函式。A setting and a partial updater. */
export type PrefsState<T> = readonly [T, (changes: Partial<T>) => void]

function usePrefs<T>(key: string, defaults: T, sanitize: (raw: unknown) => T): PrefsState<T> {
  const [stored, setStored] = useLocalStorage<unknown>(key, defaults)
  const prefs = sanitize(stored)
  const update = useCallback((changes: Partial<T>) => {
    setStored((prev: unknown) => ({ ...sanitize(prev), ...changes }))
  }, [setStored, sanitize])
  return [prefs, update] as const
}

/** BGM 設定（`pref_story_bgm`）。The BGM settings. */
export function useBgmPrefs(): PrefsState<BgmPrefs> {
  return usePrefs(BGM_PREFS_KEY, DEFAULT_BGM_PREFS, sanitizeBgmPrefs)
}

/** 語音設定（`pref_story_voice`）。The voice settings. */
export function useVoicePrefs(): PrefsState<VoicePrefs> {
  return usePrefs(VOICE_PREFS_KEY, DEFAULT_VOICE_PREFS, sanitizeVoicePrefs)
}

/** 自動播放設定（`pref_story_auto`）。The auto-play settings. */
export function useAutoPrefs(): PrefsState<AutoPrefs> {
  return usePrefs(AUTO_PREFS_KEY, DEFAULT_AUTO_PREFS, sanitizeAutoPrefs)
}
