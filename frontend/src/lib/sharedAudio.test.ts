import { describe, expect, it } from 'vitest'
import { SILENT_WAV, createSharedAudio, type SharedMedia } from './sharedAudio'
import { VoicePlayer } from './voicePlayer'

/** 可以決定 play() 結果的假音訊元素。A controllable fake audio element. */
class FakeMedia implements SharedMedia {
  src = ''
  onended: (() => void) | null = null
  onerror: (() => void) | null = null
  plays: string[] = []
  pauses = 0
  pending: { resolve: () => void; reject: (e: unknown) => void }[] = []
  play(): Promise<void> {
    this.plays.push(this.src)
    return new Promise<void>((resolve, reject) => this.pending.push({ resolve, reject }))
  }
  pause(): void {
    this.pauses++
  }
}

const flush = () => new Promise((r) => setTimeout(r, 0))

function setup() {
  const media = new FakeMedia()
  const shared = createSharedAudio(media)
  const changes: (number | null)[] = []
  const errors: number[] = []
  const ended: number[] = []
  const player = new VoicePlayer<number>({
    createAudio: (url) => shared.create(url),
    onChange: (key) => changes.push(key),
    onError: (key) => errors.push(key),
    onEnded: (key) => ended.push(key),
  })
  return { media, shared, player, changes, errors, ended }
}

describe('createSharedAudio', () => {
  it('每一句都用同一個元素播放，換網址即可', () => {
    const { media, player } = setup()
    player.toggle(1, '/v/a')
    player.toggle(2, '/v/b')
    expect(media.plays).toEqual(['/v/a', '/v/b'])
    expect(media.src).toBe('/v/b')
  })

  it('換句時舊那句的 play() 被中斷（AbortError）不會讓新的那句失敗', async () => {
    const { media, player, errors, changes } = setup()
    player.toggle(1, '/v/a')
    player.toggle(2, '/v/b')
    media.pending[0].reject(new DOMException('aborted', 'AbortError'))
    await flush()
    expect(errors).toEqual([])
    expect(changes.at(-1)).toBe(2)
  })

  it('元素的 ended、error 只轉給目前這句', () => {
    const { media, player, ended, errors } = setup()
    player.toggle(1, '/v/a')
    media.onended?.()
    expect(ended).toEqual([1])
    player.toggle(2, '/v/b')
    media.onerror?.()
    expect(errors).toEqual([2])
    // 已經停止：元素再發事件也沒人接
    media.onended?.()
    expect(ended).toEqual([1])
  })

  it('停止會暫停元素', () => {
    const { media, player } = setup()
    player.toggle(1, '/v/a')
    player.stop()
    expect(media.pauses).toBe(1)
  })

  it('unlock 在沒播放時播一段無聲音訊，播起來後暫停', async () => {
    const { media, shared } = setup()
    shared.unlock()
    expect(media.plays).toEqual([SILENT_WAV])
    media.pending[0].resolve()
    await flush()
    expect(media.pauses).toBe(1)
  })

  it('unlock 的無聲音訊還沒播起來就開始播語音時，不會把語音停掉', async () => {
    const { media, shared, player } = setup()
    shared.unlock()
    player.toggle(1, '/v/a')
    media.pending[0].resolve()
    await flush()
    expect(media.pauses).toBe(0)
    expect(media.src).toBe('/v/a')
  })

  it('正在播語音時 unlock 什麼都不做', () => {
    const { media, shared, player } = setup()
    player.toggle(1, '/v/a')
    shared.unlock()
    expect(media.plays).toEqual(['/v/a'])
  })
})
