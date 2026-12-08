/**
 * 劇情流程圖的台詞抽屜（D12）：列出節點的台詞，有卡的台詞可以跳到卡片，有語音的台詞可以播放，
 * 有 point 的台詞可以下載存檔。
 * The line drawer: a node's lines, card chips that jump to /cards, voice
 * playback, and save downloads.
 *
 * - `kind=choice`：顯示成選項清單，每個選項標出它通往哪個節點。
 * - `kind=bgv`：背景語音，較淡的樣式；存檔改用它的播放位置（後端處理）。
 * - 語音：存檔鍵左邊的播放鍵；同一時間只播一句，換節點、關閉抽屜時停止。沒有語音（旁白）
 *   或後端沒有素材來源（`capabilities.voices=false`）時改成停用的靜音喇叭圖示（不顯示文字或提示框）。選項列不放。
 * - BGM：說話者旁顯示這句的曲名（`StoryLine.bgm`，跟著台詞語言，規則見 `lib/storyBgm`），播放中切換曲子的
 *   台詞以「→」連接兩首。BGM 由頁面的播放器播（`useStoryBgm`，和語音可以同時播，就像遊戲裡語音疊在 BGM 上）：
 *   點選台詞或播那句語音時換成那句的曲子（`lineTrack`）；`capabilities.bgm=true` 時每首曲名也是播放鍵，
 *   按下改播那首，再按一次靜音。同一首 BGM 的所有台詞都顯示播放中。
 * - 縮圖 230×129（三款統一成魔女的夜宴存檔縮圖的原尺寸，計畫書 §7 方案 D）；手機寬度（< sm）放在文字上方、
 *   拉滿整列寬（比例不變），寬螢幕在文字左邊。
 * - 語音音量與靜音照聲音設定（`pref_story_voice`，頁首音量面板與偏好設定頁共用），即時套用到正在播的那句。
 * - 自動播放（計畫書 §9.2，規則在 `lib/storyAudio`）：寬螢幕從選取的台詞（沒有選取時第一句）開始，一句一句往下選取
 *   並平滑捲到中間。手機寬度（< sm）從按下時畫面最上面那句開始，只顯示正在播的那一句、固定在清單頂端，換句時播
 *   像遊戲換畫面的動畫（新縮圖交疊淡入、文字浮現，縮圖沒變時只有文字動；`index.css` 的 `story-*-in`）。按下開始
 *   時先解鎖語音元素，之後計時器裡的播放才不會被 iOS Safari 擋下。有語音的播完再等，沒有語音的等設定的時間，背景語音跳過；讀完自動讀下一頁，節點只有一條出路時接著
 *   播下一個節點，遇到選項或分歧停下。再按一次、手動按語音鍵、關閉抽屜時停止；手動點別句從那句接著播。
 */

import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { toast } from 'sonner'
import { ChevronDown, Download, FastForward, Loader2, Play, Square, VolumeX, X } from 'lucide-react'
import { FluencyTidesAPI } from '../../api/client'
import { StoryAPI } from '../../api/story'
import { useStoryLines } from '../../hooks/useStoryLines'
import { useLocalStorage } from '../../hooks/useStoredState'
import { useAutoPrefs, useVoicePrefs } from '../../hooks/useStoryAudioPrefs'
import type { StoryBgm } from '../../hooks/useStoryBgm'
import { useIsMobile } from '../../hooks/useIsMobile'
import { useVoicePlayer } from '../../hooks/useVoicePlayer'
import { describeApiError } from '../../lib/apiError'
import { autoLineAction, autoNextNode, autoWaitMs, nextAutoStep } from '../../lib/storyAudio'
import { bgmTooltip, bgmTrackTitle, bgmTracks, lineTrack } from '../../lib/storyBgm'
import { withCardFullView } from '../../lib/cardBrowse'
import { cardPageUrl } from '../../lib/storyParams'
import { cn } from '../../lib/utils'
import { FIELD_FOCUS } from '../../lib/interactionStyles'
import { describeVoiceFailure } from '../../lib/voicePlayer'
import { pathTo, pathVariables, localizedTitle, type StoryGraph, type StoryNode } from '@/features/graph-views/engines/story-flowchart'
import type { StoryCardAnnotation, StoryLine, StoryManifest } from '../../types/story'
import { Button } from '../ui/button'
import { ErrorNote } from '../shared/ErrorNote'

/** 台詞顯示語言。Text display mode. */
type TextMode = 'both' | 'ja-JP' | 'zh-Hant'

const TYPE_LABEL: Record<string, string> = {
  scene: '場景', choice: '選項場景', option: '選項', merge: '合流', condition: '條件分歧', ending: '結局', route_exit: '路線出口',
}

/** {@link StoryLineDrawer} 的 props。Props of {@link StoryLineDrawer}. */
export interface StoryLineDrawerProps {
  gameId: string
  manifest: StoryManifest
  graph: StoryGraph
  node: StoryNode
  selectedLine: number | null
  kindFilter: string | null
  /** 頁面的 BGM 播放器。The page BGM player. */
  bgm: StoryBgm
  onSelectLine: (lineId: number | null) => void
  onOpenNode: (nodeKey: string) => void
  onClose: () => void
}

/**
 * 台詞抽屜。The line drawer.
 * @param props - 見 {@link StoryLineDrawerProps}。See {@link StoryLineDrawerProps}.
 * @returns 抽屜 JSX。Drawer JSX.
 */
export function StoryLineDrawer({
  gameId, manifest, graph, node, selectedLine, kindFilter, bgm, onSelectLine, onOpenNode, onClose,
}: StoryLineDrawerProps) {
  const navigate = useNavigate()
  const [textMode, setTextMode] = useLocalStorage<TextMode>('story-text-mode', 'both')
  const [slot, setSlot] = useLocalStorage<string>(`story-save-slot:${gameId}`, manifest.save_slots[0]?.id ?? 'quick')
  const [preset, setPreset] = useState<string>('')
  const [minSeq, setMinSeq] = useState(0)
  const [pendingSeq, setPendingSeq] = useState<number | null>(null)
  const [saving, setSaving] = useState<number | null>(null)
  const [jumping, setJumping] = useState<number | null>(null)
  const lines = useStoryLines(gameId, manifest.build_id, node.line_count ? node.key : null, minSeq)
  const all = useMemo(() => lines.data?.pages.flatMap((p) => p.lines) ?? [], [lines.data])
  const total = lines.data?.pages[0]?.total ?? node.line_count ?? 0
  const listRef = useRef<HTMLDivElement>(null)
  const sentinel = useRef<HTMLDivElement>(null)
  const canSave = manifest.capabilities.saves && manifest.save_slots.length > 0
  const canPlay = manifest.capabilities.voices === true
  // 播放鍵是 line_id（不同台詞可能共用同一個語音檔，用檔名當鍵會讓兩個按鈕一起顯示播放中）
  const voiceOf = useRef(new Map<number, string>())
  // 自動播放中，語音播完（或失敗）的那句：等它的下一步
  const [voiceDone, setVoiceDone] = useState<{ id: number; failed: boolean } | null>(null)
  const onVoiceError = useCallback((lineId: number, _url: string, cause: unknown) => {
    setVoiceDone({ id: lineId, failed: true })
    const voice = voiceOf.current.get(lineId)
    const probe = voice ? () => StoryAPI.probeVoice(gameId, voice) : () => Promise.resolve()
    void describeVoiceFailure(cause, probe, (e) => describeApiError(e).message)
      .then((message) => toast.error(`語音播放失敗：${message}`, { description: voice }))
  }, [gameId])
  const [voicePrefs] = useVoicePrefs()
  const [autoPrefs] = useAutoPrefs()
  const voice = useVoicePlayer<number>(onVoiceError, {
    volume: voicePrefs.volume,
    muted: !voicePrefs.enabled,
    onEnded: (id) => setVoiceDone({ id, failed: false }),
  })
  const { stop: stopVoice } = voice
  const canPlayMusic = bgm.available
  const { play: playBgm } = bgm
  const tabTitles = useMemo(() => Object.fromEntries(graph.tabs.map((t) => [t.key, localizedTitle(t, 'zh-Hant')])), [graph.tabs])
  const byKey = useMemo(() => new Map(graph.nodes.map((n) => [n.key, n])), [graph])
  const pathVars = useMemo(() => pathVariables(pathTo(graph, node.key)), [graph, node.key])
  const choiceEdges = useMemo(
    () => graph.edges.filter((e) => e.from === node.key && (e.kind ?? 'normal') === 'branch').sort((a, b) => (a.order ?? 0) - (b.order ?? 0)),
    [graph.edges, node.key],
  )

  // 換節點時重設（語音也停掉；關閉抽屜時元件卸載，由 useVoicePlayer 停止）。BGM 由頁面跟著節點換
  useEffect(() => {
    setMinSeq(0)
    setPendingSeq(null)
    listRef.current?.scrollTo({ top: 0 })
    stopVoice()
  }, [node.key, gameId, stopVoice])

  const playVoice = (line: StoryLine) => {
    if (!line.voice) return
    voiceOf.current.set(line.line_id, line.voice)
    // 開始播（不是停止）時，BGM 換成這句的曲子
    if (voice.playing !== line.line_id) playBgm(lineTrack(line))
    voice.toggle(line.line_id, StoryAPI.voiceUrl(gameId, line.voice))
  }

  // 網址指定的台詞（`line=` 是 line_id）：先問它的 seq，再確定會載入到它所在的頁。
  // 第一頁最多讀到 MAX_LINES_PAGE，更後面的由下面的 pending 機制逐頁往下讀。
  // 換節點或換台詞時舊的 locate 結果作廢（cancelled），不會套到新選的節點上。
  const selectedInList = selectedLine !== null ? all.find((l) => l.line_id === selectedLine) : undefined
  useEffect(() => {
    if (selectedLine === null || selectedInList || !node.line_count) return
    let cancelled = false
    const nodeKey = node.key
    StoryAPI.locate(gameId, { lineId: selectedLine })
      .then((loc) => {
        if (cancelled) return
        if (loc.node_key !== nodeKey) {
          toast.warning(`台詞 ${selectedLine} 不在這個節點`, {
            description: `它在「${localizedTitle(byKey.get(loc.node_key) ?? { title: loc.node_key }, 'ja-JP')}」`,
          })
          return
        }
        setMinSeq(loc.seq)
        setPendingSeq(loc.seq)
      })
      .catch((e) => {
        if (!cancelled) toast.error(`無法定位台詞 ${selectedLine}：${describeApiError(e).message}`)
      })
    return () => { cancelled = true }
  }, [gameId, node.key, node.line_count, selectedLine, selectedInList, byKey])

  // 自動播放（§9.2）。onSelectLine 等回調每次 render 都是新的，放進 ref，effect 才不會每次 render 都重設計時器
  const [auto, setAuto] = useState(false)
  const autoRef = useRef(auto)
  autoRef.current = auto
  // 手機寬度（和抽屜佔滿全寬、縮圖改放上方的 sm 斷點一致）
  const narrow = useIsMobile(640)

  // 選取的台詞捲到可見範圍。寬螢幕自動播放時平滑捲動；手機自動播放（focusMode）只顯示 stage 那一句、固定在頂端，
  // 換句時記下上一句的縮圖，讓新縮圖蓋在它上面淡入。依賴台詞 id：讀下一頁時 selectedInList 會變成新物件，不能因此再跑一次
  const scrollTargetId = selectedInList?.line_id
  const focusMode = auto && narrow
  const focusRef = useRef(focusMode)
  focusRef.current = focusMode
  const allRef = useRef(all)
  allRef.current = all
  const [stage, setStage] = useState<{ id: number; prevThumb: string | null } | null>(null)
  useEffect(() => {
    if (!focusMode) {
      setStage(null)
      if (scrollTargetId === undefined) return
      listRef.current?.querySelector(`[data-line="${scrollTargetId}"]`)
        ?.scrollIntoView({ block: 'center', behavior: autoRef.current ? 'smooth' : 'auto' })
      return
    }
    if (scrollTargetId === undefined) return // 下一句還在讀：先留著目前這句
    setStage((prev) => {
      if (prev?.id === scrollTargetId) return prev
      const prevThumb = prev ? allRef.current.find((l) => l.line_id === prev.id)?.thumb ?? null : null
      return { id: scrollTargetId, prevThumb }
    })
  }, [scrollTargetId, focusMode])
  const stageId = stage?.id
  useLayoutEffect(() => {
    if (stageId === undefined) return
    if (listRef.current) listRef.current.scrollTop = 0
    // 先載入後面兩句的縮圖（其他列隱藏、縮圖是 lazy，不預先載入的話換句時圖還沒到）
    const at = allRef.current.findIndex((l) => l.line_id === stageId)
    for (const next of allRef.current.slice(at + 1, at + 3)) {
      if (next.thumb) new Image().src = StoryAPI.thumbUrl(gameId, next.thumb)
    }
  }, [stageId, gameId])

  /** 清單裡超過一半露出在畫面上的第一句（手機從這句開始自動播放）。The first line more than half visible. */
  const topVisibleLine = (): number | undefined => {
    const list = listRef.current
    if (!list) return undefined
    const top = list.getBoundingClientRect().top
    for (const row of list.querySelectorAll<HTMLElement>('li[data-line]')) {
      const box = row.getBoundingClientRect()
      if (box.bottom - top > box.height / 2) return Number(row.dataset.line)
    }
    return undefined
  }

  // 選取的台詞（點選或網址指定）：BGM 換成那句的曲子。依賴台詞 id 而不是 selectedInList：讀下一頁時它會變成
  // 新物件，不能因此蓋掉使用者用曲名鍵改播的曲子。playBgm 在 BGM 對應表載入後會換新，這時再跑一次，讓網址
  // 指定的台詞在對應表到之前選取時也能換曲（同一首不重播，所以不影響已經在播的曲子）
  const selectedRef = useRef(selectedInList)
  selectedRef.current = selectedInList
  const selectedId = selectedInList?.line_id
  useEffect(() => {
    const line = selectedRef.current
    if (selectedId !== undefined && line) playBgm(lineTrack(line))
  }, [selectedId, playBgm])

  const stopAuto = useCallback((message?: string) => {
    setAuto(false)
    if (message) toast.info(message)
  }, [])
  const voiceOn = canPlay && voicePrefs.enabled
  const autoActions = {
    /** 這句之後：下一句、讀下一頁（由 pendingSeq 讀到後選取），或離開節點。After a line. */
    advance: (from: StoryLine) => {
      const step = nextAutoStep(all, from.seq, !!lines.hasNextPage)
      if (step.type === 'line') onSelectLine(step.line.line_id)
      else if (step.type === 'load') setPendingSeq(step.seq)
      else autoActions.leave()
    },
    /** 節點播完：只有一條出路就接著播，否則停下。Leave the node. */
    leave: () => {
      const next = autoNextNode(graph, node.key)
      if (next) onOpenNode(next)
      else stopAuto('自動播放已停止：這裡之後要選擇路線，或劇情已經結束')
    },
    select: onSelectLine,
    startVoice: (line: StoryLine) => {
      if (voice.playing !== line.line_id) playVoice(line)
    },
    prefs: autoPrefs,
  }
  const autoActionsRef = useRef(autoActions)
  autoActionsRef.current = autoActions

  // 自動播放：選到一句（或換節點）時決定怎麼處理它
  const firstLineId = all[0]?.line_id
  const nothingSelected = selectedLine === null
  useEffect(() => {
    if (!auto) return
    const act = autoActionsRef.current
    const line = selectedRef.current
    if (!line) {
      if (!node.line_count) act.leave() // 合流等沒有台詞的節點：直接往下
      else if (nothingSelected && firstLineId !== undefined) act.select(firstLineId)
      return // 網址指定的台詞還在讀：等它
    }
    const action = autoLineAction(line, voiceOn)
    if (action === 'stop') return stopAuto('自動播放已停止：到選項了')
    if (action === 'skip') return act.advance(line)
    if (action === 'voice') {
      setVoiceDone(null)
      act.startVoice(line)
      return
    }
    const timer = window.setTimeout(() => autoActionsRef.current.advance(line), autoWaitMs(line, act.prefs))
    return () => window.clearTimeout(timer)
  }, [auto, selectedId, node.key, node.line_count, firstLineId, nothingSelected, voiceOn, stopAuto])

  // 自動播放：這句的語音播完再等 voiceGap；讀取失敗時改用沒有語音的等待時間
  useEffect(() => {
    const line = selectedRef.current
    if (!auto || !voiceDone || !line || voiceDone.id !== line.line_id) return
    const { prefs } = autoActionsRef.current
    const ms = voiceDone.failed ? autoWaitMs(line, prefs) : prefs.voiceGap * 1000
    const timer = window.setTimeout(() => autoActionsRef.current.advance(line), ms)
    return () => window.clearTimeout(timer)
  }, [auto, voiceDone, selectedId])

  // 「下一句有卡」與網址指定的台詞：逐頁往下讀，等到那一句載入後選取；全部讀完仍找不到就提示並放棄
  useEffect(() => {
    if (pendingSeq === null || !lines.data) return
    const found = all.find((l) => l.seq === pendingSeq)
    if (found) {
      setPendingSeq(null)
      if (found.line_id !== selectedLine) onSelectLine(found.line_id)
    } else if (lines.isError) {
      // 讀下一頁失敗：放棄（錯誤已由下方的 ErrorNote 顯示），不要一直重試
      setPendingSeq(null)
    } else if (lines.hasNextPage) {
      if (!lines.isFetchingNextPage) lines.fetchNextPage()
    } else if (!lines.isFetching) {
      setPendingSeq(null)
      toast.warning(`這個節點沒有第 ${pendingSeq + 1} 句（資料可能已更新）`)
    }
  }, [pendingSeq, all, lines, onSelectLine, selectedLine])

  // 捲到底自動讀下一頁
  useEffect(() => {
    const el = sentinel.current
    if (!el || typeof IntersectionObserver === 'undefined') return
    const io = new IntersectionObserver((entries) => {
      // 手機自動播放只顯示一句，底部標記一直在畫面內：不在這裡讀，由自動播放需要時再讀下一頁
      if (focusRef.current) return
      if (entries.some((e) => e.isIntersecting) && lines.hasNextPage && !lines.isFetchingNextPage) lines.fetchNextPage()
    }, { root: listRef.current, rootMargin: '400px' })
    io.observe(el)
    return () => io.disconnect()
  }, [lines])

  const matchesKind = (line: StoryLine) =>
    (line.annotations.cards ?? []).some((c) => !kindFilter || c.card_type === kindFilter)

  const nextAnnotated = async () => {
    const current = selectedInList?.seq ?? -1
    const local = all.find((l) => l.seq > current && matchesKind(l))
    if (local) return onSelectLine(local.line_id)
    try {
      const page = await StoryAPI.getLines(gameId, node.key, 0, 1, current)
      if (page.next_annotated_seq === null) toast.info('後面沒有有卡的台詞了')
      else setPendingSeq(page.next_annotated_seq)
    } catch (e) {
      toast.error(describeApiError(e).message)
    }
  }

  const jumpToCards = async (line: StoryLine, card: StoryCardAnnotation) => {
    setJumping(line.line_id)
    try {
      // 後端只給 note id（不依賴 Anki）；這裡才查 card id，Anki 沒開時才會失敗
      const page = await FluencyTidesAPI.browseCards({ q: `nid:${card.note_ids.join(',')}`, pageSize: 50 })
      // 帶上全螢幕看卡標記：手機的卡片頁清單下方沒有卡面，直接打開看卡畫面；電腦並排時這個標記不起作用
      navigate(withCardFullView(cardPageUrl(card.note_ids, page.cards[0]?.card_id)))
    } catch (e) {
      toast.error(`無法查詢卡片：${describeApiError(e).message}`)
    } finally {
      setJumping(null)
    }
  }

  const download = async (line: StoryLine) => {
    const slotInfo = manifest.save_slots.find((s) => s.id === slot) ?? manifest.save_slots[0]
    if (!slotInfo) return
    setSaving(line.line_id)
    try {
      const blob = await StoryAPI.createSave(gameId, { line_id: line.line_id, slot: slotInfo.id, route_preset: preset || null })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = slotInfo.filename
      document.body.appendChild(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
      toast.success(`已下載 ${slotInfo.filename}`, { description: manifest.save_install_hint ?? undefined })
    } catch (e) {
      toast.error(`存檔產生失敗：${describeApiError(e).message}`)
    } finally {
      setSaving(null)
    }
  }

  /** 說話者旁的 BGM 曲名（沒有 BGM 時不顯示）；有播放能力時每首曲名是播放鍵。BGM titles beside the speaker. */
  const bgmChip = (line: StoryLine): ReactNode => {
    const tracks = bgmTracks(line)
    if (!tracks.length) return null
    return (
      <span className="flex min-w-0 items-center gap-0.5" title={bgmTooltip(line)}>
        <span aria-hidden="true">♪</span>
        {tracks.map((t, i) => {
          const title = bgmTrackTitle(t, textMode)
          const playingThis = bgm.state.code === t.code && bgm.state.status !== 'off' && bgm.state.status !== 'error'
          return (
            <Fragment key={`${t.ord}:${t.code}`}>
              {i > 0 && <span aria-hidden="true">→</span>}
              {canPlayMusic ? (
                <button type="button" aria-pressed={playingThis}
                  aria-label={playingThis ? `停止播放 BGM：${title}` : `播放 BGM：${title}`}
                  className={cn('inline-flex min-w-0 items-center gap-0.5 rounded px-1 hover:bg-accent',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring', playingThis && 'bg-accent text-foreground')}
                  onClick={(ev) => { ev.stopPropagation(); playBgm(playingThis ? null : t.code, true) }}>
                  {playingThis ? <Square className="h-2.5 w-2.5 shrink-0 fill-current" /> : <Play className="h-2.5 w-2.5 shrink-0" />}
                  <span className="truncate">{title}</span>
                </button>
              ) : (
                <span className="truncate">{title}</span>
              )}
            </Fragment>
          )
        })}
      </span>
    )
  }

  const text = (line: StoryLine) => {
    const ja = line.texts['ja-JP']
    const zh = line.texts['zh-Hant']
    if (textMode === 'ja-JP') return [ja]
    if (textMode === 'zh-Hant') return [zh ?? ja]
    return zh ? [ja, zh] : [ja]
  }

  return (
    <aside className="absolute inset-y-0 right-0 z-30 flex w-full flex-col border-l bg-background shadow-xl sm:w-[440px]"
      aria-label="台詞">
      <header className="space-y-2 border-b p-3">
        <div className="flex items-start gap-2">
          <div className="min-w-0 flex-1">
            <p className="text-xs text-muted-foreground">
              {TYPE_LABEL[node.type] ?? node.type}
              {node.chapter_label && ` · ${node.chapter_label}`}
              {` · ${total.toLocaleString()} 句`}
            </p>
            <h3 className="truncate text-base font-semibold" title={localizedTitle(node, 'ja-JP') || node.condition || node.key}>
              {localizedTitle(node, 'ja-JP') || node.condition || node.key}
            </h3>
            {node.condition && node.type === 'condition' && localizedTitle(node, 'ja-JP') && (
              <p className="text-xs text-muted-foreground">{node.condition}</p>
            )}
          </div>
          <Button size="icon" variant="ghost" className="h-8 w-8" onClick={onClose} aria-label="關閉">
            <X className="h-4 w-4" />
          </Button>
        </div>
        {/* 手機寬度：工具排成一列（按鈕用短名稱、存檔欄位限寬） */}
        <div className="flex flex-wrap items-center gap-1.5 text-xs sm:gap-2">
          <div className="inline-flex rounded-md border p-0.5" role="group" aria-label="台詞語言">
            {(['both', 'ja-JP', 'zh-Hant'] as const).map((m) => (
              <button key={m} type="button" onClick={() => setTextMode(m)} aria-pressed={textMode === m}
                className={cn('rounded px-2 py-0.5', textMode === m ? 'bg-primary text-primary-foreground' : 'hover:bg-accent')}>
                {m === 'both' ? '雙語' : m === 'ja-JP' ? '日' : '繁'}
              </button>
            ))}
          </div>
          {node.line_count || auto ? (
            <Button size="sm" variant={auto ? 'default' : 'outline'} className="h-7 px-2 text-xs" aria-pressed={auto}
              title={auto ? '停止自動播放' : narrow ? '從畫面最上面那句一句一句自動播放；等待時間在偏好設定調整' : '從選取的台詞（沒有選取時從第一句）一句一句自動播放；等待時間在偏好設定調整'}
              onClick={() => {
                if (!auto) {
                  // 開始時在這次點擊裡解鎖語音元素（iOS 之後才允許計時器裡播放）
                  voice.unlock()
                  // 手機：從畫面最上面那句開始
                  const top = narrow ? topVisibleLine() : undefined
                  if (top !== undefined && top !== selectedLine) onSelectLine(top)
                }
                setAuto(!auto)
              }}>
              {auto ? <Square className="mr-1 h-3 w-3 fill-current" /> : <FastForward className="mr-1 h-3 w-3" />}
              <span className="sm:hidden">{auto ? '停止' : '自動'}</span>
              <span className="hidden sm:inline">{auto ? '停止自動' : '自動播放'}</span>
            </Button>
          ) : null}
          {node.line_count ? (
            <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={nextAnnotated}>
              <ChevronDown className="mr-1 h-3 w-3" />
              <span className="sm:hidden">下一卡</span><span className="hidden sm:inline">下一句有卡</span>
            </Button>
          ) : null}
          {canSave && (
            <>
              <select className={cn("h-7 min-w-0 max-w-[7rem] rounded-md border bg-background px-1 sm:max-w-none", FIELD_FOCUS)} value={slot} onChange={(e) => setSlot(e.target.value)}
                aria-label="存檔欄位">
                {manifest.save_slots.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
              </select>
              {manifest.route_presets.length > 0 && (
                <select className={cn("h-7 rounded-md border bg-background px-1", FIELD_FOCUS)} value={preset} onChange={(e) => setPreset(e.target.value)}
                  aria-label="路線旗標" title="疊上進入這條路線的好感旗標（之後的選項仍會影響路線）">
                  <option value="">不加路線旗標</option>
                  {manifest.route_presets.map((p) => <option key={p} value={p}>{tabTitles[p] ?? p} 路線旗標</option>)}
                </select>
              )}
            </>
          )}
        </div>
        {Object.keys(pathVars).length > 0 && (
          <p className="truncate text-[11px] text-muted-foreground" title="沿選取路徑累加的變數，存檔會寫入這些值">
            路徑變數：{Object.entries(pathVars).map(([k, v]) => `${k}=${v}`).join(', ')}
          </p>
        )}
      </header>

      <div ref={listRef} className="min-h-0 flex-1 overflow-y-auto">
        {node.type === 'condition' || node.type === 'route_exit' ? (
          <div className="space-y-2 p-4 text-sm">
            <p className="text-muted-foreground">{node.type === 'condition' ? '這是自動分歧點，沒有台詞。去向：' : '路線出口。'}</p>
            {graph.edges.filter((e) => e.from === node.key).map((e) => (
              <button key={e.to} type="button" className="block w-full rounded-md border px-3 py-2 text-left hover:bg-accent"
                onClick={() => onOpenNode(e.to)}>
                {e.label && <span className="mr-2 text-xs text-muted-foreground">{e.label}</span>}
                {localizedTitle(byKey.get(e.to) ?? { title: e.to }, 'ja-JP')}
              </button>
            ))}
          </div>
        ) : lines.isError ? (
          <div className="p-3"><ErrorNote title="無法載入台詞" error={lines.error} /></div>
        ) : lines.isLoading ? (
          <div className="flex items-center gap-2 p-4 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />載入台詞…</div>
        ) : (
          <ol className="divide-y">
            {all.map((line) => {
              const cards = (line.annotations.cards ?? []).filter((c) => !kindFilter || c.card_type === kindFilter)
              const selected = line.line_id === selectedLine
              // 選項列是選單、不是台詞，不放播放鍵；其他台詞都放，沒有語音時停用
              const showPlay = line.kind !== 'choice'
              const playable = canPlay && !!line.voice
              const playingThis = voice.playing === line.line_id
              // 手機自動播放中正在顯示的那句（其他句隱藏）。隱藏的列重新顯示時 CSS 動畫會重新播放
              const staged = focusMode && stage?.id === line.line_id
              const thumbChanged = staged && stage.prevThumb !== line.thumb
              return (
                <li key={line.line_id} data-line={line.line_id}
                  className={cn('group relative px-3 py-2 text-sm', selected && 'bg-amber-50 dark:bg-amber-950/30',
                    focusMode && stage && !staged && 'hidden',
                    line.kind === 'bgv' && 'opacity-60')}
                  onClick={() => onSelectLine(selected ? null : line.line_id)}>
                  <div className="flex flex-col gap-2 sm:flex-row">
                    {manifest.capabilities.thumbs && line.thumb && (staged ? (
                      // 新縮圖蓋在上一張上面淡入；圖載入完才開始播，免得動畫播完圖才出現
                      <div className="relative mt-0.5 aspect-[230/129] w-full shrink-0 overflow-hidden rounded">
                        {thumbChanged && stage.prevThumb && (
                          <img src={StoryAPI.thumbUrl(gameId, stage.prevThumb)} alt="" aria-hidden="true"
                            className="absolute inset-0 h-full w-full object-cover" />
                        )}
                        <img src={StoryAPI.thumbUrl(gameId, line.thumb)} alt="" width={230} height={129}
                          className={cn('absolute inset-0 h-full w-full object-cover', thumbChanged && 'motion-safe:animate-story-thumb-in')}
                          style={thumbChanged ? { animationPlayState: 'paused' } : undefined}
                          onLoad={(e) => { e.currentTarget.style.animationPlayState = 'running' }}
                          onError={(e) => { e.currentTarget.style.animationPlayState = 'running' }} />
                      </div>
                    ) : (
                      <img src={StoryAPI.thumbUrl(gameId, line.thumb)} alt="" loading="lazy" width={230} height={129}
                        className="mt-0.5 aspect-[230/129] h-auto w-full shrink-0 self-start rounded object-cover sm:w-[230px] sm:max-w-[50%]"
                        onError={(e) => { (e.target as HTMLImageElement).style.display = 'none' }} />
                    ))}
                    <div className={cn('min-w-0 flex-1 space-y-0.5', staged && 'motion-safe:animate-story-text-in')}>
                      <div className="flex items-center gap-1 text-[11px] text-muted-foreground">
                        <span>#{line.seq + 1}</span>
                        {line.speaker && <span className="font-medium text-foreground">{line.speakers['zh-Hant'] && textMode === 'zh-Hant' ? line.speakers['zh-Hant'] : line.speaker}</span>}
                        {line.kind === 'bgv' && <span className="rounded bg-muted px-1">背景語音</span>}
                        {line.attrs.is_h === true && <span className="rounded bg-pink-100 px-1 text-pink-700 dark:bg-pink-950 dark:text-pink-300">H</span>}
                        {bgmChip(line)}
                      </div>
                      {line.kind === 'choice' ? (
                        <div className="space-y-1">
                          <p className="text-xs text-muted-foreground">選項</p>
                          {choiceEdges.length ? choiceEdges.map((e) => (
                            <button key={e.to} type="button" className="block w-full rounded border px-2 py-1 text-left hover:bg-accent"
                              onClick={(ev) => { ev.stopPropagation(); onOpenNode(e.to) }}>
                              {e.label ?? localizedTitle(byKey.get(e.to) ?? { title: e.to }, 'ja-JP')}
                              <span className="ml-1 text-xs text-muted-foreground">→ {localizedTitle(byKey.get(e.to) ?? { title: e.to }, 'ja-JP')}</span>
                            </button>
                          )) : text(line).map((t, i) => <p key={i}>{t}</p>)}
                        </div>
                      ) : (
                        text(line).map((t, i) => (
                          <p key={i} className={cn('whitespace-pre-wrap [overflow-wrap:anywhere]', i === 1 && 'text-muted-foreground')}>{t}</p>
                        ))
                      )}
                      {(cards.length > 0 || (canSave && line.can_save) || showPlay) && (
                        <div className="flex flex-wrap items-center gap-1 pt-1">
                          {cards.map((c) => (
                            <button key={`${c.card_type}:${c.verb}`} type="button" disabled={jumping === line.line_id}
                              className="rounded-full border border-blue-300 bg-blue-50 px-2 py-0.5 text-[11px] text-blue-800 hover:bg-blue-100 dark:border-blue-800 dark:bg-blue-950 dark:text-blue-200"
                              title={`跳到卡片（${c.note_ids.length} 張筆記）`}
                              onClick={(ev) => { ev.stopPropagation(); jumpToCards(line, c) }}>
                              {c.label}{c.verb ? `：${c.verb}` : ''}
                            </button>
                          ))}
                          <div className="ml-auto flex items-center gap-1">
                            {showPlay && (playable ? (
                              <button type="button" aria-pressed={playingThis}
                                aria-label={playingThis ? '停止播放語音' : '播放這一句的語音'}
                                title={playingThis ? '停止播放' : '播放語音'}
                                className={cn('inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-muted-foreground',
                                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                                  playingThis ? 'bg-accent text-foreground opacity-100' : 'opacity-70 hover:bg-accent hover:opacity-100 group-hover:opacity-100')}
                                onClick={(ev) => { ev.stopPropagation(); if (auto) stopAuto(); playVoice(line) }}>
                                {playingThis ? <Square className="h-3 w-3 fill-current" /> : <Play className="h-3 w-3" />}
                                {playingThis ? '停止' : '語音'}
                              </button>
                            ) : (
                              // 沒有語音：只用「靜音喇叭」圖示表示，不顯示文字或提示框（螢幕閱讀器讀 aria-label）
                              <button type="button" disabled aria-label={canPlay ? '這句沒有語音' : '沒有語音素材來源'}
                                className="inline-flex cursor-not-allowed items-center rounded px-1.5 py-0.5 text-muted-foreground opacity-40"
                                onClick={(ev) => ev.stopPropagation()}>
                                <VolumeX className="h-3 w-3" aria-hidden="true" />
                              </button>
                            ))}
                            {canSave && line.can_save && (
                              <button type="button" disabled={saving === line.line_id}
                                className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-muted-foreground opacity-70 hover:bg-accent hover:opacity-100 group-hover:opacity-100"
                                title={line.kind === 'bgv' ? '背景語音沒有自己的位置：下載它播放位置那句的存檔' : '下載這一句的存檔'}
                                onClick={(ev) => { ev.stopPropagation(); download(line) }}>
                                {saving === line.line_id ? <Loader2 className="h-3 w-3 animate-spin" /> : <Download className="h-3 w-3" />}
                                存檔
                              </button>
                            )}
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                </li>
              )
            })}
          </ol>
        )}
        <div ref={sentinel} className="h-8">
          {lines.isFetchingNextPage && <Loader2 className="mx-auto h-4 w-4 animate-spin text-muted-foreground" />}
        </div>
      </div>
    </aside>
  )
}
