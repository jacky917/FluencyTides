import { useCallback, useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { toast } from 'sonner'
import { StoryAPI } from '../api/story'
import { describeApiError } from '../lib/apiError'
import { BgmPlayer, type BgmContext, type BgmState } from '../lib/bgmPlayer'
import { BGM_PREFS_KEY, DEFAULT_BGM_PREFS, canPlayBgm, entryTrack, nodeTrack, sanitizeBgmPrefs, type BgmPrefs } from '../lib/storyBgm'
import { describeVoiceFailure } from '../lib/voicePlayer'
import type { StoryBgmMap, StoryManifest } from '../types/story'
import { useLocalStorage } from './useStoredState'

/** 沒有播放器時的狀態。The state without a player. */
const NO_PLAYER: BgmState = { code: null, status: 'idle' }

/**
 * 下載音檔；HTTP 錯誤轉成例外（失敗原因由 {@link describeVoiceFailure} 再請求一次取得）。
 * Downloads an audio file; HTTP errors throw.
 */
async function fetchAudio(url: string): Promise<ArrayBuffer> {
  const res = await fetch(url)
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.arrayBuffer()
}

/** {@link useStoryBgm} 的回傳值。What {@link useStoryBgm} returns. */
export interface StoryBgm {
  /** 這款遊戲能不能播 BGM（`capabilities.bgm`）。Whether this game has BGM. */
  available: boolean
  /** BGM 對應表（還沒載入時 undefined）。The BGM map. */
  map: StoryBgmMap | undefined
  /** 要播的曲子與播放器狀態。The wanted track and the status. */
  state: BgmState
  /** 設定（開關、音量）。The settings. */
  prefs: BgmPrefs
  /** 改設定。Change the settings. */
  setPrefs: (changes: Partial<BgmPrefs>) => void
  /**
   * 換曲：代號、null（靜音）；undefined 不做事。`retry` 時失敗過的同一首會重試。
   * Switch to a code or silence (null); undefined does nothing.
   */
  play: (code: string | null | undefined, retry?: boolean) => void
  /** 在使用者手勢裡呼叫，解除瀏覽器的自動播放限制。Unlock autoplay from a gesture. */
  unlock: () => void
}

/**
 * 劇情流程圖頁的 BGM（頁面層級一個播放器，計畫書 D2～D4、§6）。
 * The story page's BGM: one player per page.
 *
 * - 進頁面播標題畫面 BGM（網址帶 `node=` 時播那個節點的）；之後 `nodeKey` 改變時換成節點的曲子，沒有台詞的節點
 *   與取消選取沿用目前的曲子。台詞的曲子由抽屜呼叫 {@link StoryBgm.play}。
 * - 頁面卸載或換遊戲時停止並釋放。
 * - 瀏覽器擋下自動播放時，頁面上第一次 `pointerdown`／`keydown` 自動解除。
 * - 播放失敗時跳出提示（再請求一次音檔取得後端的錯誤訊息）。
 *
 * The title BGM plays on entering (or the URL node's track); selecting a node
 * switches to its track; nodes without lines keep the current one. Stops on
 * unmount. The first pointer or key event unlocks a blocked autoplay.
 * @param gameId - 遊戲。The game.
 * @param manifest - manifest（還沒載入時 undefined）。The manifest.
 * @param nodeKey - 選取的節點。The selected node.
 * @returns 見 {@link StoryBgm}。See {@link StoryBgm}.
 */
export function useStoryBgm(gameId: string, manifest: StoryManifest | undefined, nodeKey: string | null): StoryBgm {
  const available = !!manifest && canPlayBgm(manifest.capabilities)
  const mapQuery = useQuery({
    queryKey: ['story', 'bgm-map', gameId, manifest?.build_id],
    queryFn: () => StoryAPI.getBgmMap(gameId),
    enabled: available,
    staleTime: Infinity,
  })
  const map = mapQuery.data
  const [stored, setStored] = useLocalStorage<unknown>(BGM_PREFS_KEY, DEFAULT_BGM_PREFS)
  const prefs = sanitizeBgmPrefs(stored)
  const prefsRef = useRef(prefs)
  prefsRef.current = prefs
  const [player, setPlayer] = useState<BgmPlayer | null>(null)
  const [state, setState] = useState<BgmState>(NO_PLAYER)

  useEffect(() => {
    if (!mapQuery.isError) return
    toast.error(`BGM 對應表讀取失敗：${describeApiError(mapQuery.error).message}`)
  }, [mapQuery.isError, mapQuery.error])

  // 每款遊戲一個播放器；卸載或換遊戲時停止並釋放
  useEffect(() => {
    if (!available) return
    const p = new BgmPlayer({
      createContext: () => new AudioContext() as unknown as BgmContext,
      fetchAudio,
      onChange: setState,
      onError: (code, _url, cause) => {
        void describeVoiceFailure(cause, () => StoryAPI.probeBgm(gameId, code), (e) => describeApiError(e).message)
          .then((message) => toast.error(`BGM 播放失敗：${message}`, { description: code }))
      },
      enabled: prefsRef.current.enabled,
      volume: prefsRef.current.volume,
    })
    setPlayer(p)
    setState(p.state)
    return () => {
      p.dispose()
      setPlayer(null)
      setState(NO_PLAYER)
    }
  }, [available, gameId])

  useEffect(() => player?.setEnabled(prefs.enabled), [player, prefs.enabled])
  useEffect(() => player?.setVolume(prefs.volume), [player, prefs.volume])

  const play = useCallback((code: string | null | undefined, retry = false) => {
    if (!player || code === undefined) return
    if (code === null) return player.play(null)
    player.play({ code, url: StoryAPI.bgmUrl(gameId, code), loop: map?.tracks[code]?.loop ?? null }, retry)
  }, [player, gameId, map])

  // 進頁面：標題畫面 BGM（或網址節點的）；之後跟著選取的節點換曲
  const startedWith = useRef<BgmPlayer | null>(null)
  useEffect(() => {
    if (!player || !map) return
    if (startedWith.current !== player) {
      startedWith.current = player
      play(entryTrack(map, nodeKey))
    } else {
      play(nodeTrack(map, nodeKey))
    }
  }, [player, map, nodeKey, play])

  const unlock = useCallback(() => player?.unlock(), [player])

  // 瀏覽器擋下自動播放：頁面上第一次點擊或按鍵時解除
  useEffect(() => {
    if (state.status !== 'blocked') return
    const opts = { capture: true } as const
    const onGesture = () => unlock()
    document.addEventListener('pointerdown', onGesture, opts)
    document.addEventListener('keydown', onGesture, opts)
    return () => {
      document.removeEventListener('pointerdown', onGesture, opts)
      document.removeEventListener('keydown', onGesture, opts)
    }
  }, [state.status, unlock])

  const setPrefs = useCallback((changes: Partial<BgmPrefs>) => {
    setStored({ ...prefsRef.current, ...changes })
  }, [setStored])

  return { available, map, state, prefs, setPrefs, play, unlock }
}
