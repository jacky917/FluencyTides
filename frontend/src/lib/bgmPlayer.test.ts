import { describe, expect, it, vi } from 'vitest'
import { BgmPlayer, audioSampleRate, loopSeconds, type BgmContext, type BgmRequest, type BgmState } from './bgmPlayer'

/** 可排程參數：記下每次呼叫。Records scheduled values. */
class FakeParam {
  private current = 1
  /** 直接指定 value 的紀錄。Direct assignments to value. */
  assigned: number[] = []
  events: [string, number, number][] = []
  get value() { return this.current }
  set value(v: number) { this.assigned.push(v); this.current = v }
  setValueAtTime(v: number, t: number) { this.events.push(['set', v, t]); this.current = v }
  linearRampToValueAtTime(v: number, t: number) { this.events.push(['ramp', v, t]) }
  cancelScheduledValues(t: number) { this.events.push(['cancel', 0, t]) }
}

class FakeGain {
  gain = new FakeParam()
  connected = false
  connect() { this.connected = true }
  disconnect() { this.connected = false }
}

class FakeSource {
  buffer: unknown = null
  loop = false
  loopStart = 0
  loopEnd = 0
  onended: (() => void) | null = null
  startedAt: number | null = null
  stoppedAt: number | null = null
  connect() {}
  disconnect() {}
  start(t = 0) { this.startedAt = t }
  stop(t = 0) { this.stoppedAt = t }
}

class FakeContext {
  currentTime = 10
  state = 'running'
  destination = {}
  onstatechange: (() => void) | null = null
  sources: FakeSource[] = []
  gains: FakeGain[] = []
  closed = false
  createGain() { const g = new FakeGain(); this.gains.push(g); return g }
  createBufferSource() { const s = new FakeSource(); this.sources.push(s); return s }
  decodeAudioData() { return Promise.resolve({ duration: 120, sampleRate: 44100 }) }
  resume() { return Promise.resolve() }
  close() { this.closed = true; return Promise.resolve() }
}

/** 帶 Vorbis 識別標頭的假音檔。A fake file with a Vorbis identification header. */
function vorbisFile(rate: number): ArrayBuffer {
  const bytes = new Uint8Array(64)
  bytes.set([0x4f, 0x67, 0x67, 0x53]) // "OggS"
  const at = 28
  bytes.set([0x01, ...'vorbis'.split('').map((c) => c.charCodeAt(0))], at)
  bytes[at + 11] = 2
  new DataView(bytes.buffer).setUint32(at + 12, rate, true)
  return bytes.buffer
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0))

const req = (code: string, loop: BgmRequest['loop'] = null): BgmRequest => ({ code, url: `/bgm/${code}`, loop })

function setup(opts: { enabled?: boolean; state?: string; fetch?: (url: string) => Promise<ArrayBuffer> } = {}) {
  const contexts: FakeContext[] = []
  const states: BgmState[] = []
  const fetchAudio = vi.fn(opts.fetch ?? (async () => vorbisFile(48000)))
  const onError = vi.fn()
  const player = new BgmPlayer({
    createContext: () => {
      const ctx = new FakeContext()
      if (opts.state) ctx.state = opts.state
      contexts.push(ctx)
      return ctx as unknown as BgmContext
    },
    fetchAudio,
    onChange: (s) => states.push(s),
    onError,
    enabled: opts.enabled ?? true,
    volume: 0.5,
  })
  return { player, contexts, states, fetchAudio, onError, ctx: () => contexts[0] }
}

describe('audioSampleRate（從檔頭讀原本的取樣率）', () => {
  it('Vorbis 讀識別標頭、Opus 一律 48000、其他為 null', () => {
    expect(audioSampleRate(new Uint8Array(vorbisFile(44100)))).toBe(44100)
    expect(audioSampleRate(new Uint8Array(vorbisFile(48000)))).toBe(48000)
    const opus = new Uint8Array(40)
    opus.set('OpusHead'.split('').map((c) => c.charCodeAt(0)), 28)
    expect(audioSampleRate(opus)).toBe(48000)
    expect(audioSampleRate(new Uint8Array([0xff, 0xfb, 0x90, 0x00]))).toBeNull()
  })
})

describe('loopSeconds（取樣點換算成秒）', () => {
  it('換算、結尾夾在音檔長度內、太短或沒有時為 null', () => {
    expect(loopSeconds({ start: 48000, end: 480000 }, 48000, 60)).toEqual({ start: 1, end: 10 })
    expect(loopSeconds({ start: 48000, end: 4800000 }, 48000, 60)).toEqual({ start: 1, end: 60 })
    expect(loopSeconds({ start: 48000, end: 48001 }, 48000, 60)).toBeNull()
    expect(loopSeconds(null, 48000, 60)).toBeNull()
  })
})

describe('BgmPlayer', () => {
  it('播一首：循環段用原檔取樣率換算、淡入、音量在主音量節點', async () => {
    const { player, ctx, states } = setup()
    player.play(req('BGM28', { start: 96000, end: 960000 }))
    expect(player.state).toEqual({ code: 'BGM28', status: 'loading' })
    await flush()
    const [source] = ctx().sources
    expect(source.loop).toBe(true)
    // 解碼後是 44100（AudioContext 的取樣率），循環段要用檔頭的 48000 換算
    expect([source.loopStart, source.loopEnd]).toEqual([2, 20])
    expect(source.startedAt).toBe(10)
    const [master, gain] = ctx().gains
    expect(master.gain.value).toBe(0.5)
    expect(gain.gain.events).toEqual([['set', 0, 10], ['ramp', 1, 10.4]])
    expect(states.at(-1)).toEqual({ code: 'BGM28', status: 'playing' })
  })

  it('新曲子的音量節點一開始就是 0（排在淡出結束後才開始時不會先以 1 漏出來）', async () => {
    const { player, ctx } = setup()
    player.play(req('A'))
    await flush()
    expect(ctx().gains[1].gain.assigned[0]).toBe(0)
  })

  it('檔頭讀不出取樣率（例：MP3）時忽略循環段、整首循環', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    const { player, ctx } = setup({ fetch: async () => new Uint8Array([0xff, 0xfb, 0x90, 0x00]).buffer })
    player.play(req('BGM28', { start: 96000, end: 960000 }))
    await flush()
    expect(ctx().sources[0]).toMatchObject({ loop: true, loopStart: 0, loopEnd: 0 })
    expect(warn).toHaveBeenCalledTimes(1)
    warn.mockRestore()
  })

  it('開始播放時出錯：狀態是 error 並回報', async () => {
    const { player, ctx, onError } = setup()
    player.play(req('A'))
    ctx().createBufferSource = () => { throw new Error('nope') }
    await flush()
    expect(player.state).toEqual({ code: 'A', status: 'error' })
    expect(onError).toHaveBeenCalledTimes(1)
  })

  it('沒有循環段時整首循環', async () => {
    const { player, ctx } = setup()
    player.play(req('BGM52'))
    await flush()
    expect(ctx().sources[0]).toMatchObject({ loop: true, loopStart: 0, loopEnd: 0 })
  })

  it('同一首不重播', async () => {
    const { player, ctx, fetchAudio } = setup()
    player.play(req('BGM28'))
    await flush()
    player.play(req('BGM28'))
    await flush()
    expect(fetchAudio).toHaveBeenCalledTimes(1)
    expect(ctx().sources).toHaveLength(1)
  })

  it('換曲：舊的淡出後停止，新的等淡出結束才開始', async () => {
    const { player, ctx } = setup()
    player.play(req('A'))
    await flush()
    ctx().currentTime = 20
    player.play(req('B'))
    const [a] = ctx().sources
    expect(ctx().gains[1].gain.events.slice(-1)).toEqual([['ramp', 0, 20.4]])
    expect(a.stoppedAt).toBe(20.4)
    await flush()
    expect(ctx().sources[1].startedAt).toBe(20.4)
    expect(player.state).toEqual({ code: 'B', status: 'playing' })
  })

  it('快速連換：以最後一次為準，先發的下載晚回來也丟掉', async () => {
    const pending = new Map<string, (b: ArrayBuffer) => void>()
    const { player, ctx } = setup({ fetch: (url) => new Promise((resolve) => pending.set(url, resolve)) })
    player.play(req('A'))
    player.play(req('B'))
    pending.get('/bgm/B')!(vorbisFile(48000))
    await flush()
    pending.get('/bgm/A')!(vorbisFile(48000))
    await flush()
    expect(ctx().sources).toHaveLength(1)
    expect(player.state).toEqual({ code: 'B', status: 'playing' })
  })

  it('null 淡出靜音', async () => {
    const { player, ctx } = setup()
    player.play(req('A'))
    await flush()
    player.play(null)
    expect(ctx().sources[0].stoppedAt).toBe(10.4)
    expect(player.state).toEqual({ code: null, status: 'idle' })
  })

  it('關掉時不建音訊環境、不下載；打開後接著播最後要求的曲子', async () => {
    const { player, contexts, fetchAudio } = setup({ enabled: false })
    player.play(req('A'))
    player.play(req('B'))
    await flush()
    expect(contexts).toHaveLength(0)
    expect(fetchAudio).not.toHaveBeenCalled()
    expect(player.state).toEqual({ code: 'B', status: 'off' })
    player.setEnabled(true)
    await flush()
    expect(fetchAudio).toHaveBeenCalledWith('/bgm/B')
    expect(player.state.status).toBe('playing')
    player.setEnabled(false)
    expect(contexts[0].sources[0].stoppedAt).toBe(10.4)
    expect(player.state.status).toBe('off')
  })

  it('瀏覽器擋下自動播放：先解碼等著，變成 running 後才播', async () => {
    const { player, ctx } = setup({ state: 'suspended' })
    player.play(req('A'))
    await flush()
    expect(player.state).toEqual({ code: 'A', status: 'blocked' })
    expect(ctx().sources).toHaveLength(0)
    const resume = vi.spyOn(ctx(), 'resume')
    player.unlock()
    expect(resume).toHaveBeenCalled()
    ctx().state = 'running'
    ctx().onstatechange?.()
    expect(ctx().sources).toHaveLength(1)
    expect(player.state.status).toBe('playing')
  })

  it('等手勢時又換曲：恢復後只播最後那首', async () => {
    const { player, ctx } = setup({ state: 'suspended' })
    player.play(req('A'))
    await flush()
    player.play(req('B'))
    await flush()
    expect(player.state).toEqual({ code: 'B', status: 'blocked' })
    ctx().state = 'running'
    ctx().onstatechange?.()
    expect(ctx().sources).toHaveLength(1)
    expect(player.state).toEqual({ code: 'B', status: 'playing' })
  })

  it('讀取失敗：回報一次；同一首不自動重試，retry 才重試', async () => {
    let fail = true
    const { player, onError, fetchAudio } = setup({
      fetch: async () => {
        if (fail) throw new Error('HTTP 404')
        return vorbisFile(48000)
      },
    })
    player.play(req('A'))
    await flush()
    expect(player.state).toEqual({ code: 'A', status: 'error' })
    expect(onError).toHaveBeenCalledTimes(1)
    expect(onError.mock.calls[0].slice(0, 2)).toEqual(['A', '/bgm/A'])
    player.play(req('A'))
    await flush()
    expect(fetchAudio).toHaveBeenCalledTimes(1)
    fail = false
    player.play(req('A'), true)
    await flush()
    expect(player.state.status).toBe('playing')
  })

  it('解碼後只留最近兩首', async () => {
    const { player, fetchAudio } = setup()
    for (const code of ['A', 'B', 'A', 'C', 'B', 'A']) {
      player.play(req(code))
      await flush()
    }
    // A、B 第一次下載；回到 A 用快取；C 擠掉 B；B 重新下載並擠掉 A；A 重新下載
    expect(fetchAudio.mock.calls.map((c) => c[0])).toEqual(['/bgm/A', '/bgm/B', '/bgm/C', '/bgm/B', '/bgm/A'])
  })

  it('音量夾在 0～1', async () => {
    const { player, ctx } = setup()
    player.play(req('A'))
    await flush()
    player.setVolume(2)
    expect(ctx().gains[0].gain.value).toBe(1)
    player.setVolume(-1)
    expect(ctx().gains[0].gain.value).toBe(0)
  })

  it('dispose：停止、關閉音訊環境，之後回來的下載不播', async () => {
    let resolve: (b: ArrayBuffer) => void = () => {}
    const { player, ctx } = setup({ fetch: () => new Promise((r) => { resolve = r }) })
    player.play(req('A'))
    player.dispose()
    resolve(vorbisFile(48000))
    await flush()
    expect(ctx().closed).toBe(true)
    expect(ctx().sources).toHaveLength(0)
    player.play(req('B'))
    expect(player.state.code).toBe('A')
  })
})
