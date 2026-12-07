/**
 * 台詞語音播放的 React 包裝：{@link VoicePlayer} 加上「正在播哪一句」的狀態，卸載時自動停止。
 * 音量與靜音即時套用到正在播的那句。所有句子共用同一個音訊元素（見 `lib/sharedAudio`），自動播放才不會被
 * iOS Safari 擋下。
 * React wrapper around {@link VoicePlayer}: exposes the playing key and stops
 * on unmount; volume and mute apply immediately. All clips share one element
 * so timed auto-play is not blocked on iOS.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { createSharedAudio, type SharedAudio } from '../lib/sharedAudio'
import { VoicePlayer, type VoicePlayerOptions } from '../lib/voicePlayer'

/** {@link useVoicePlayer} 的音訊設定。Audio options. */
export interface VoicePlayerAudioOptions<K> {
  /** 音量 0–1（預設 1），改變時套用到正在播的那句。Volume 0–1, applied live. */
  volume?: number
  /** 靜音（預設 false），改變時套用到正在播的那句。Mute, applied live. */
  muted?: boolean
  /** 一句自然播完時呼叫（見 {@link VoicePlayerOptions.onEnded}）。Called when a clip ends. */
  onEnded?: (key: K) => void
}

/** {@link useVoicePlayer} 的回傳值。Return value of {@link useVoicePlayer}. */
export interface VoicePlayerControls<K> {
  /** 正在播放的鍵（沒有時為 null）。The playing key, or null. */
  playing: K | null
  /** 播放或停止這一句。Play or stop a clip. */
  toggle: (key: K, url: string) => void
  /** 停止播放。Stop playback. */
  stop: () => void
  /** 在使用者手勢中呼叫，讓之後計時器裡的播放不被擋（例：按「自動播放」時）。Call from a gesture. */
  unlock: () => void
}

/**
 * 一次只播一句的語音播放器。A one-at-a-time voice player.
 * @param onError - 播放失敗時呼叫（狀態已重設成停止）。Called on failure (state already reset).
 * @param audioOptions - 音量、靜音、播完通知（每次 render 都採用最新的值）。Volume, mute and end callback.
 * @returns 播放狀態與控制函式。Playback state and controls.
 */
export function useVoicePlayer<K>(
  onError: (key: K, url: string, cause: unknown) => void,
  audioOptions: VoicePlayerAudioOptions<K> = {},
): VoicePlayerControls<K> {
  const [playing, setPlaying] = useState<K | null>(null)
  const onErrorRef = useRef(onError)
  useEffect(() => {
    onErrorRef.current = onError
  }, [onError])
  const optionsRef = useRef(audioOptions)
  useEffect(() => {
    optionsRef.current = audioOptions
  })
  // 共用的音訊元素（音量、靜音改變時要套用），第一次播放或解鎖時才建立
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const sharedRef = useRef<SharedAudio | null>(null)
  const shared = useCallback((): SharedAudio => {
    if (!sharedRef.current) {
      const audio = new Audio()
      audio.preload = 'auto'
      audioRef.current = audio
      sharedRef.current = createSharedAudio(audio)
    }
    return sharedRef.current
  }, [])
  const playerRef = useRef<VoicePlayer<K> | null>(null)
  const player = useCallback((): VoicePlayer<K> => {
    const opts: VoicePlayerOptions<K> = {
      createAudio: (url) => {
        const clip = shared().create(url)
        const audio = audioRef.current
        if (audio) {
          const { volume, muted } = optionsRef.current
          if (volume !== undefined) audio.volume = volume
          audio.muted = !!muted
        }
        return clip
      },
      onChange: setPlaying,
      onError: (key, url, cause) => onErrorRef.current(key, url, cause),
      onEnded: (key) => optionsRef.current.onEnded?.(key),
    }
    playerRef.current ??= new VoicePlayer<K>(opts)
    return playerRef.current
  }, [shared])

  const { volume, muted } = audioOptions
  useEffect(() => {
    const audio = audioRef.current
    if (!audio) return
    if (volume !== undefined) audio.volume = volume
    audio.muted = !!muted
  }, [volume, muted])

  useEffect(() => () => playerRef.current?.stop(), [])

  const toggle = useCallback((key: K, url: string) => player().toggle(key, url), [player])
  const stop = useCallback(() => playerRef.current?.stop(), [])
  const unlock = useCallback(() => shared().unlock(), [shared])
  return { playing, toggle, stop, unlock }
}
