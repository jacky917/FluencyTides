/**
 * 台詞語音播放的 React 包裝：{@link VoicePlayer} 加上「正在播哪一句」的狀態，卸載時自動停止。
 * 音量與靜音即時套用到正在播的那句，之後新建的音訊元素也照用。
 * React wrapper around {@link VoicePlayer}: exposes the playing key and stops
 * on unmount; volume and mute apply to the playing clip immediately.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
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
  // 目前的音訊元素（音量、靜音改變時要套用）；換句後舊的元素已停止，改到也沒關係
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const playerRef = useRef<VoicePlayer<K> | null>(null)
  const player = useCallback((): VoicePlayer<K> => {
    const opts: VoicePlayerOptions<K> = {
      createAudio: (url) => {
        const audio = new Audio(url)
        audio.preload = 'auto'
        const { volume, muted } = optionsRef.current
        if (volume !== undefined) audio.volume = volume
        audio.muted = !!muted
        audioRef.current = audio
        return audio
      },
      onChange: setPlaying,
      onError: (key, url, cause) => onErrorRef.current(key, url, cause),
      onEnded: (key) => optionsRef.current.onEnded?.(key),
    }
    playerRef.current ??= new VoicePlayer<K>(opts)
    return playerRef.current
  }, [])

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
  return { playing, toggle, stop }
}
