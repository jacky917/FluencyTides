/**
 * 劇情流程圖的 BGM 播放器（Web Audio API）：一次只播一首，換曲時淡出再淡入，照遊戲的 `.sli` 循環段反覆。
 * 不依賴 DOM（`AudioContext` 與下載由呼叫端提供），所以可以在 node 環境測試。
 *
 * The story flowchart's BGM player: one track at a time, fade out then in on
 * a switch, looping the game's `.sli` section. The audio context and the
 * download are injected, so it runs (and is tested) without a DOM.
 *
 * - 換曲：目前那首淡出（{@link BgmPlayerOptions.fadeSeconds}）後停止，新的一首等淡出結束才開始並淡入，兩首不會
 *   疊在一起。每次換曲帶遞增的序號，還在下載時又換了曲，舊的下載回來就丟掉（以最後一次為準）。
 * - 同一首再要求一次不重播（換到同曲的節點時不中斷）。
 * - 循環段：`.sli` 是原檔的取樣點；`decodeAudioData` 會重新取樣成 `AudioContext` 的取樣率，所以先從檔頭讀出
 *   原本的取樣率（{@link audioSampleRate}）再換算成秒。沒有循環段、或檔頭讀不出取樣率（例：MP3）時整首循環
 *   （猜錯取樣率會跳到錯的位置，不如整首循環）。
 * - 自動播放限制：`AudioContext` 不是 `running`（還沒有使用者手勢）時解碼好的曲子先留著、狀態是 `blocked`，
 *   呼叫端在下一次手勢時呼叫 {@link BgmPlayer.unlock}，`statechange` 變成 `running` 後開始播。
 * - 關掉（`enabled=false`）時淡出，之後不建 `AudioContext`、不下載；記得要播的曲子，打開時接著播。
 * - 解碼後的音訊只留最近兩首（解碼後是 32-bit 浮點：秒數 × 取樣率 × 聲道 × 4 bytes，3 分鐘的立體聲約 70 MB），
 *   音檔本身靠瀏覽器 HTTP 快取。
 * - 開始播放失敗（例：瀏覽器拒絕建立節點）時狀態是 `error`，並呼叫 {@link BgmPlayerOptions.onError}。
 */

/** 可排程的音訊參數（`AudioParam` 的子集）。The subset of `AudioParam` used. */
export interface BgmParam {
  value: number
  setValueAtTime(value: number, time: number): unknown
  linearRampToValueAtTime(value: number, time: number): unknown
  cancelScheduledValues(time: number): unknown
}

/** 音量節點（`GainNode` 的子集）。The subset of `GainNode` used. */
export interface BgmGain {
  gain: BgmParam
  connect(destination: never): unknown
  disconnect(): void
}

/** 解碼後的音訊（`AudioBuffer` 的子集）。The subset of `AudioBuffer` used. */
export interface BgmBuffer {
  duration: number
  sampleRate: number
}

/** 播放來源（`AudioBufferSourceNode` 的子集）。The subset of `AudioBufferSourceNode` used. */
export interface BgmSource {
  buffer: BgmBuffer | null
  loop: boolean
  loopStart: number
  loopEnd: number
  onended: (() => void) | null
  connect(destination: never): unknown
  disconnect(): void
  start(when?: number): void
  stop(when?: number): void
}

/** 音訊環境（`AudioContext` 的子集）。The subset of `AudioContext` used. */
export interface BgmContext {
  readonly currentTime: number
  readonly state: string
  readonly destination: unknown
  onstatechange: (() => void) | null
  createGain(): BgmGain
  createBufferSource(): BgmSource
  decodeAudioData(data: ArrayBuffer): Promise<BgmBuffer>
  resume(): Promise<void>
  close(): Promise<void>
}

/**
 * 播放器狀態。Player status.
 *
 * - `off`：使用者關掉 BGM。Turned off by the user.
 * - `idle`：沒有要播的曲子（靜音）。Nothing to play.
 * - `loading`：下載、解碼中。Downloading or decoding.
 * - `blocked`：等使用者手勢才能播（瀏覽器的自動播放限制）。Waiting for a user gesture.
 * - `playing`：播放中。Playing.
 * - `error`：這首讀取或解碼失敗。The track failed.
 */
export type BgmStatus = 'off' | 'idle' | 'loading' | 'blocked' | 'playing' | 'error'

/** 播放器目前的狀態：要播的曲目代號與狀態。The wanted track and the status. */
export interface BgmState {
  code: string | null
  status: BgmStatus
}

/** 要播的一首。A track to play. */
export interface BgmRequest {
  /** 曲目代號。The track code. */
  code: string
  /** 音檔網址。The audio URL. */
  url: string
  /** 循環段（取樣點）；null 表示整首循環。The loop section in sample frames, or null. */
  loop: { start: number; end: number } | null
}

/** {@link BgmPlayer} 的設定。Options of {@link BgmPlayer}. */
export interface BgmPlayerOptions {
  /** 建立音訊環境（瀏覽器用 `new AudioContext()`），第一次需要播放時才呼叫。Creates the context lazily. */
  createContext: () => BgmContext
  /** 下載音檔。Downloads an audio file. */
  fetchAudio: (url: string) => Promise<ArrayBuffer>
  /** 狀態改變時呼叫。Called on every state change. */
  onChange: (state: BgmState) => void
  /** 一首讀取或解碼失敗時呼叫一次。Called once when a track fails. */
  onError: (code: string, url: string, cause: unknown) => void
  /** 一開始是否打開。Initially enabled. */
  enabled: boolean
  /** 一開始的音量（0～1）。Initial volume, 0–1. */
  volume: number
  /** 淡出、淡入的秒數（預設 0.4）。Fade length in seconds. */
  fadeSeconds?: number
}

/** 解碼後最多留幾首。Decoded tracks kept. */
const DECODED_KEPT = 2

/**
 * 從音檔的檔頭讀出原本的取樣率：Ogg Vorbis 讀識別標頭，Ogg Opus 一律 48000；其他格式（例 MP3）回 null。
 * Reads the original sample rate from the file header: the Vorbis
 * identification header, 48000 for Opus, null otherwise.
 * @param bytes - 音檔開頭（至少前幾百位元組）。The start of the file.
 * @returns 取樣率；讀不出來時為 null。The sample rate, or null.
 */
export function audioSampleRate(bytes: Uint8Array): number | null {
  const end = Math.min(bytes.length, 512)
  for (let i = 0; i + 8 <= end; i++) {
    // Vorbis 識別標頭：0x01 "vorbis" 版本(4) 聲道(1) 取樣率(4, little-endian)
    if (i + 16 <= end && bytes[i] === 0x01 && String.fromCharCode(...bytes.subarray(i + 1, i + 7)) === 'vorbis') {
      const rate = (bytes[i + 12] | (bytes[i + 13] << 8) | (bytes[i + 14] << 16) | (bytes[i + 15] << 24)) >>> 0
      return rate > 0 ? rate : null
    }
    // Opus 一律以 48 kHz 解碼，.sli 的取樣點也是 48 kHz
    if (String.fromCharCode(...bytes.subarray(i, i + 8)) === 'OpusHead') return 48000
  }
  return null
}

/**
 * 把取樣點的循環段換算成秒。終點超出音檔時夾到音檔結尾；夾完後不到 0.1 秒（含起點在終點之後）時回 null，
 * 改成整首循環。
 * Converts a loop section to seconds. The end is clamped to the duration;
 * null when the result is shorter than 0.1 s.
 * @param loop - 循環段（取樣點）。The loop section in frames.
 * @param sampleRate - 原檔的取樣率。The file's sample rate.
 * @param duration - 解碼後的長度（秒）。The decoded duration.
 * @returns 秒數，或 null。Seconds, or null.
 */
export function loopSeconds(
  loop: BgmRequest['loop'],
  sampleRate: number,
  duration: number,
): { start: number; end: number } | null {
  if (!loop || sampleRate <= 0) return null
  const start = loop.start / sampleRate
  const end = Math.min(loop.end / sampleRate, duration)
  return end - start >= 0.1 ? { start, end } : null
}

/** 解碼後的一首。A decoded track. */
interface Decoded {
  buffer: BgmBuffer
  /** 原檔的取樣率（換算循環段用）；檔頭讀不出來時為 null。The file's sample rate, or null when unknown. */
  rate: number | null
}

/** 正在播（或正在淡出）的一首。A track being played. */
interface Voice {
  source: BgmSource
  gain: BgmGain
}

/**
 * 一次只播一首的 BGM 播放器。Plays one BGM track at a time.
 */
export class BgmPlayer {
  private readonly opts: BgmPlayerOptions
  private readonly fade: number
  private ctx: BgmContext | null = null
  private master: BgmGain | null = null
  private current: Voice | null = null
  /** 目前淡出結束的時間（新曲子從這之後才開始）。When the current fade-out ends. */
  private fadeEnd = 0
  private want: BgmRequest | null = null
  private pending: { req: BgmRequest; decoded: Decoded } | null = null
  private readonly decoded = new Map<string, Decoded>()
  private seq = 0
  private enabled: boolean
  private volume: number
  private status: BgmStatus
  private disposed = false

  constructor(opts: BgmPlayerOptions) {
    this.opts = opts
    this.fade = opts.fadeSeconds ?? 0.4
    this.enabled = opts.enabled
    this.volume = clampVolume(opts.volume)
    this.status = opts.enabled ? 'idle' : 'off'
  }

  /** 目前的狀態。The current state. */
  get state(): BgmState {
    return { code: this.want?.code ?? null, status: this.status }
  }

  /**
   * 換成這首（null＝淡出靜音）。同一首不重播；`retry` 為 true 時失敗過的同一首會重試。
   * Switch to a track (null fades to silence). The same track is not
   * restarted unless it failed and `retry` is set.
   * @param req - 要播的曲子，或 null。The track, or null.
   * @param retry - 失敗過的同一首要不要重試。Retry a failed track.
   */
  play(req: BgmRequest | null, retry = false): void {
    if (this.disposed) return
    const same = (req?.code ?? null) === (this.want?.code ?? null)
    if (same && !(retry && this.status === 'error')) return
    this.want = req
    this.run()
  }

  /**
   * 打開或關掉。關掉時淡出；打開時接著播最後要求的那首。
   * Turn playback on or off; turning on resumes the last requested track.
   * @param enabled - 是否打開。Whether enabled.
   */
  setEnabled(enabled: boolean): void {
    if (this.disposed || enabled === this.enabled) return
    this.enabled = enabled
    this.run()
  }

  /**
   * 設定音量（0～1，超出範圍會夾住）。Set the volume (clamped to 0–1).
   * @param volume - 音量。The volume.
   */
  setVolume(volume: number): void {
    this.volume = clampVolume(volume)
    if (this.ctx && this.master) setNow(this.master.gain, this.volume, this.ctx.currentTime)
  }

  /**
   * 在使用者手勢裡呼叫：恢復音訊環境，等待中的曲子會在變成 `running` 後開始播。
   * Call from a user gesture: resumes the context; a blocked track starts once it runs.
   */
  unlock(): void {
    if (this.disposed || !this.ctx) return
    this.ctx.resume().catch(() => undefined)
  }

  /** 停止並釋放音訊環境（頁面卸載時）。Stop and release the context. */
  dispose(): void {
    if (this.disposed) return
    this.disposed = true
    this.seq++
    this.pending = null
    if (this.current) stopVoice(this.current)
    this.current = null
    this.decoded.clear()
    const ctx = this.ctx
    this.ctx = null
    this.master = null
    if (ctx) {
      ctx.onstatechange = null
      ctx.close().catch(() => undefined)
    }
  }

  /** 依 `want` 與 `enabled` 重新決定要播什麼。Re-evaluate what to play. */
  private run(): void {
    const seq = ++this.seq
    this.pending = null
    this.fadeOut()
    const req = this.want
    if (!this.enabled) return this.set('off')
    if (!req) return this.set('idle')
    this.set('loading')
    this.load(req).then(
      (decoded) => {
        if (seq !== this.seq || this.disposed) return
        if (this.ctx?.state !== 'running') {
          this.pending = { req, decoded }
          this.set('blocked')
          return
        }
        this.startOrFail(req, decoded)
      },
      (cause: unknown) => {
        if (seq !== this.seq || this.disposed) return
        this.set('error')
        this.opts.onError(req.code, req.url, cause)
      },
    )
  }

  private context(): BgmContext {
    if (this.ctx) return this.ctx
    const ctx = this.opts.createContext()
    const master = ctx.createGain()
    master.gain.value = this.volume
    master.connect(ctx.destination as never)
    ctx.onstatechange = () => {
      const waiting = this.pending
      if (ctx.state === 'running' && waiting && this.ctx === ctx) {
        this.pending = null
        this.startOrFail(waiting.req, waiting.decoded)
      }
    }
    this.ctx = ctx
    this.master = master
    // 有使用者啟用過的頁面（例：從遊戲清單點進來）可以直接恢復；不行的話維持 suspended，等 unlock()
    ctx.resume().catch(() => undefined)
    return ctx
  }

  private async load(req: BgmRequest): Promise<Decoded> {
    const ctx = this.context()
    const hit = this.decoded.get(req.code)
    if (hit) {
      // 移到最後＝最近用過
      this.decoded.delete(req.code)
      this.decoded.set(req.code, hit)
      return hit
    }
    const data = await this.opts.fetchAudio(req.url)
    // decodeAudioData 會把 ArrayBuffer 轉移走，先讀檔頭
    const fileRate = audioSampleRate(new Uint8Array(data, 0, Math.min(data.byteLength, 512)))
    const buffer = await ctx.decodeAudioData(data)
    const decoded = { buffer, rate: fileRate }
    this.decoded.set(req.code, decoded)
    while (this.decoded.size > DECODED_KEPT) {
      const oldest = this.decoded.keys().next().value as string
      this.decoded.delete(oldest)
    }
    return decoded
  }

  /** 開始播；失敗時狀態變成 `error` 並通知呼叫端。Start, reporting a failure as an error. */
  private startOrFail(req: BgmRequest, decoded: Decoded): void {
    try {
      this.start(req, decoded)
    } catch (cause) {
      if (this.current) stopVoice(this.current)
      this.current = null
      this.set('error')
      this.opts.onError(req.code, req.url, cause)
    }
  }

  private start(req: BgmRequest, decoded: Decoded): void {
    const ctx = this.ctx
    const master = this.master
    if (!ctx || !master) return
    const source = ctx.createBufferSource()
    source.buffer = decoded.buffer
    source.loop = true
    if (req.loop && decoded.rate === null) {
      console.warn(`BGM ${req.code}: 讀不出原檔的取樣率，忽略循環段、整首循環`)
    }
    const loop = decoded.rate === null ? null : loopSeconds(req.loop, decoded.rate, decoded.buffer.duration)
    if (loop) {
      source.loopStart = loop.start
      source.loopEnd = loop.end
    }
    const gain = ctx.createGain()
    // 節點預設音量是 1；排在淡出結束後才開始時，在那之前先維持 0
    gain.gain.value = 0
    const at = Math.max(ctx.currentTime, this.fadeEnd)
    gain.gain.setValueAtTime(0, at)
    gain.gain.linearRampToValueAtTime(1, at + this.fade)
    source.connect(gain as never)
    gain.connect(master as never)
    source.start(at)
    this.current = { source, gain }
    this.set('playing')
  }

  /** 目前那首淡出後停止。Fade out and stop the current track. */
  private fadeOut(): void {
    const voice = this.current
    const ctx = this.ctx
    this.current = null
    if (!voice || !ctx) return
    const now = ctx.currentTime
    const param = voice.gain.gain
    param.cancelScheduledValues(now)
    param.setValueAtTime(param.value, now)
    param.linearRampToValueAtTime(0, now + this.fade)
    this.fadeEnd = now + this.fade
    voice.source.onended = () => {
      voice.source.disconnect()
      voice.gain.disconnect()
    }
    try {
      voice.source.stop(now + this.fade)
    } catch {
      // 防禦性：規格上已 start 的來源都能排程 stop，萬一瀏覽器拒絕就直接停掉、斷開
      stopVoice(voice)
    }
  }

  private set(status: BgmStatus): void {
    this.status = status
    this.opts.onChange(this.state)
  }
}

function clampVolume(volume: number): number {
  return Number.isFinite(volume) ? Math.min(1, Math.max(0, volume)) : 0
}

function setNow(param: BgmParam, value: number, now: number): void {
  param.cancelScheduledValues(now)
  param.setValueAtTime(value, now)
}

function stopVoice(voice: Voice): void {
  voice.source.onended = null
  try {
    voice.source.stop()
  } catch {
    // 已經停了
  }
  voice.source.disconnect()
  voice.gain.disconnect()
}
