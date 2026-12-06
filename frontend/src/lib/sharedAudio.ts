/**
 * 讓每一句語音共用同一個音訊元素。iOS Safari 只允許在使用者手勢中開始播放「新的」音訊元素；同一個元素一旦在
 * 手勢中播過（{@link SharedAudio.unlock}），之後換網址再 `play()` 就不會被擋。自動播放是在計時器裡換下一句，
 * 每句都建新元素會被擋下（`NotAllowedError`），所以改成共用一個元素。
 *
 * Lets every voice clip share one audio element. iOS Safari only lets a user
 * gesture start a new element; once an element has played inside a gesture
 * ({@link SharedAudio.unlock}), later `play()` calls with a new `src` are
 * allowed. Auto-play advances from timers, so a fresh element per line would
 * be blocked.
 */

import type { VoiceAudio } from './voicePlayer'

/** 共用的音訊元素需要的介面（`HTMLAudioElement` 的子集）。The subset of `HTMLAudioElement` used. */
export interface SharedMedia {
  src: string
  play(): Promise<void>
  pause(): void
  onended: ((...args: never[]) => unknown) | null
  onerror: ((...args: never[]) => unknown) | null
}

/** 0.05 秒的無聲 WAV（8 kHz、8 位元單聲道），解鎖用。A 50 ms silent WAV used to unlock. */
export const SILENT_WAV = `data:audio/wav;base64,UklGRrQBAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YZABAACA${'gICA'.repeat(133)}`

/** {@link createSharedAudio} 的回傳值。Return value of {@link createSharedAudio}. */
export interface SharedAudio {
  /**
   * 為一句語音建立播放代理（給 `VoicePlayer` 的 `createAudio`）。每次都是新物件，所以 `VoicePlayer` 仍能分辨
   * 「目前這次播放」：已被換掉的代理收到的 `play()` 拒絕、`pause()` 都不影響新的那句。
   * Creates a per-clip proxy; each is a new object so stale results are ignored.
   */
  create: (url: string) => VoiceAudio
  /**
   * 在使用者手勢中呼叫：沒在播時播一段無聲音訊，讓元素之後能在計時器裡播放。正在播語音時不用解鎖。
   * Call from a user gesture: plays silence so later timed `play()` calls are allowed.
   */
  unlock: () => void
}

/**
 * 包裝一個共用的音訊元素。Wraps one shared audio element.
 * @param media - 共用的元素（瀏覽器用 `new Audio()`）。The shared element.
 * @returns 建立代理與解鎖的函式。Proxy factory and unlock.
 */
export function createSharedAudio(media: SharedMedia): SharedAudio {
  // 目前擁有元素的代理；元素的事件只轉給它
  let active: VoiceAudio | null = null
  media.onended = () => active?.onended?.()
  media.onerror = () => active?.onerror?.()

  return {
    create(url) {
      const clip: VoiceAudio = {
        onended: null,
        onerror: null,
        play() {
          active = clip
          media.src = url
          return media.play()
        },
        pause() {
          // 已被下一句接手時不能停：元素正在播新的那句
          if (active !== clip) return
          active = null
          media.pause()
        },
      }
      return clip
    },
    unlock() {
      if (active) return
      media.src = SILENT_WAV
      let started: Promise<void> | undefined
      try {
        started = media.play()
      } catch {
        return // 解鎖失敗不影響之後：真的播放時會照常回報錯誤
      }
      // 解鎖的無聲音訊播完前就開始播語音時，不能把語音停掉
      started?.then(() => { if (!active) media.pause() }, () => undefined)
    },
  }
}
