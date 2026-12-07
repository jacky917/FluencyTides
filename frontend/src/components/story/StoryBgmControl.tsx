/**
 * 劇情流程圖頁首的聲音控制（計畫書 D4、§9.1）與換曲時的曲名浮窗（照遊戲的 `bgmtitleindicator`）。
 * The story page's sound control and the track-title popup shown on a switch.
 *
 * - 控制：一個音符鈕（聲音全關時加斜線），點開是面板：人物語音、背景音樂各一列（開關＋滑桿，和偏好設定頁
 *   同一份設定）；這款遊戲不能播 BGM 時只有語音那列。寬螢幕在鈕旁顯示目前曲名（跟著抽屜的台詞語言），手機
 *   只靠換曲浮窗與面板，省下頁首寬度；瀏覽器擋下自動播放時改成「點一下播放 BGM」。面板在點外面或按 Esc 時關上。
 * - 浮窗：開始播一首新的曲子時，流程圖左上角淡入「♪ 曲名」，幾秒後淡出；同一首重播不再顯示。
 */

import { useEffect, useRef, useState } from 'react'
import { Loader2, Music } from 'lucide-react'
import { useVoicePrefs } from '../../hooks/useStoryAudioPrefs'
import { useLocalStorage } from '../../hooks/useStoredState'
import type { StoryBgm } from '../../hooks/useStoryBgm'
import { bgmMapTitle, type BgmTextMode } from '../../lib/storyBgm'
import { cn } from '../../lib/utils'
import { StoryVolumeRows } from './StoryAudioSettings'

/** 曲名浮窗顯示的毫秒數。How long the title popup stays. */
const INDICATOR_MS = 4000

/** 抽屜的台詞語言（和 `StoryLineDrawer` 共用同一個鍵）。The drawer's text mode. */
function useTextMode(): BgmTextMode {
  const [mode] = useLocalStorage<BgmTextMode>('story-text-mode', 'both')
  return mode
}

/**
 * 頁首的聲音控制：音量圖示（點開調語音與 BGM）、目前曲名。The header sound control.
 * @param props.bgm - {@link useStoryBgm} 的回傳值。The page BGM.
 * @param props.voices - 這款遊戲有沒有語音素材來源。Whether voices are available.
 * @returns 控制 JSX；語音和 BGM 都沒有時為 null。Control JSX, or null.
 */
export function StoryAudioControl({ bgm, voices }: { bgm: StoryBgm; voices: boolean }) {
  const mode = useTextMode()
  const [voicePrefs] = useVoicePrefs()
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onPointer = (e: PointerEvent) => {
      if (!root.current?.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('pointerdown', onPointer)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onPointer)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  if (!bgm.available && !voices) return null
  const { prefs, state } = bgm
  const blocked = bgm.available && prefs.enabled && state.status === 'blocked'
  const title = bgm.available && state.code ? bgmMapTitle(bgm.map, state.code, mode) : null
  // 有一種聲音開著就顯示喇叭；全部關掉時顯示靜音
  const audible = (voices && voicePrefs.enabled) || (bgm.available && prefs.enabled)
  return (
    <div ref={root} className="relative flex min-w-0 items-center gap-1.5 rounded-md border px-1.5 py-0.5 text-xs" role="group" aria-label="聲音">
      <button type="button" aria-expanded={open} aria-haspopup="dialog" aria-label="音量設定" title="音量設定（人物語音、背景音樂）"
        className={cn('rounded p-1 hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring', open && 'bg-accent')}
        onClick={() => setOpen((o) => !o)}>
        {/* 聲音全關：音符加一條斜線（只用一個圖示，不另放喇叭） */}
        <span className={cn('relative block h-4 w-4', !audible && 'text-muted-foreground')}>
          <Music className="h-4 w-4" />
          {!audible && <span aria-hidden="true" className="absolute left-1/2 top-[-2px] h-5 w-0.5 -translate-x-1/2 rotate-45 rounded bg-current" />}
        </span>
      </button>
      {open && (
        <div role="dialog" aria-label="音量設定"
          className="absolute right-0 top-full z-40 mt-1 w-72 rounded-md border bg-popover p-3 text-popover-foreground shadow-lg">
          {/* 手機頁首不放曲名，改在面板最上面顯示 */}
          {prefs.enabled && title && (
            <p className="mb-2 flex items-center gap-1 truncate text-xs text-muted-foreground sm:hidden">
              <Music className="h-3 w-3 shrink-0" /><span className="truncate">{title}</span>
            </p>
          )}
          <StoryVolumeRows bgm={bgm.available} />
          {!bgm.available && <p className="mt-2 text-xs text-muted-foreground">這款遊戲還沒有 BGM 音檔。</p>}
          <p className="mt-2 text-xs text-muted-foreground">自動播放的等待時間在「偏好設定」調整。</p>
        </div>
      )}
      {blocked ? (
        <button type="button" className="truncate rounded px-1 text-primary underline-offset-2 hover:underline"
          onClick={bgm.unlock}>
          點一下播放 BGM
        </button>
      ) : prefs.enabled && title ? (
        <span className={cn('hidden min-w-0 max-w-[14rem] items-center gap-1 sm:flex',
          state.status === 'error' ? 'text-destructive' : 'text-muted-foreground')}
          title={state.status === 'error' ? `${title}（讀取失敗）` : title}>
          {state.status === 'loading' && <Loader2 className="h-3 w-3 shrink-0 animate-spin" />}
          <span className="truncate">{title}</span>
        </span>
      ) : null}
    </div>
  )
}

/**
 * 換曲時的曲名浮窗（放在流程圖容器裡，左上角）。The track-title popup.
 * @param props.bgm - {@link useStoryBgm} 的回傳值。The page BGM.
 * @returns 浮窗 JSX；沒有要顯示的時候為 null。Popup JSX, or null.
 */
export function StoryBgmIndicator({ bgm }: { bgm: StoryBgm }) {
  const mode = useTextMode()
  // shown.seq 每次顯示加一，計時器只跟著它重設（換曲途中的狀態變化不會取消淡出）
  const [shown, setShown] = useState<{ code: string; seq: number } | null>(null)
  const [visible, setVisible] = useState(false)
  const last = useRef<string | null>(null)
  const { code, status } = bgm.state

  useEffect(() => {
    if (status === 'idle' || status === 'off') last.current = null
    if (status !== 'playing' || !code || code === last.current) return
    last.current = code
    setShown((s) => ({ code, seq: (s?.seq ?? 0) + 1 }))
    setVisible(true)
  }, [code, status])

  const seq = shown?.seq
  useEffect(() => {
    if (seq === undefined) return
    const timer = window.setTimeout(() => setVisible(false), INDICATOR_MS)
    return () => window.clearTimeout(timer)
  }, [seq])

  if (!shown) return null
  return (
    <div role="status" aria-live="polite"
      className={cn('pointer-events-none absolute left-3 top-12 z-20 flex max-w-[60%] items-center gap-1.5 rounded-md',
        'bg-black/70 px-3 py-1.5 text-sm text-white shadow transition-opacity duration-700',
        visible ? 'opacity-100' : 'opacity-0')}>
      <Music className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      <span className="truncate">{bgmMapTitle(bgm.map, shown.code, mode)}</span>
    </div>
  )
}
