import { useEffect, useState, type KeyboardEvent } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Loader2, Sparkles, X } from 'lucide-react'
import { FluencyTidesAPI } from '../../api/client'
import { useNoteAction } from '../../hooks/useNoteAction'
import { describeApiError } from '../../lib/apiError'
import { FIELD_FOCUS } from '../../lib/interactionStyles'
import type { TtsClip } from '../../types/api'
import { Button } from '../ui/button'

/** {@link TtsAudioDialog} 的 props。Props of {@link TtsAudioDialog}. */
interface TtsAudioDialogProps {
  handlerName: string
  noteId: number
  /** 音檔要寫進的欄位（卡面連結上的）。The audio field from the link. */
  fieldName: string
  /** 卡面連結上的位置（`none`、數字或語言碼）。The slot from the link. */
  index: string
  onClose: () => void
}

const LANGUAGE_NAMES: Record<string, string> = { JA: '日文', EN: '英文', ZH: '中文' }

/**
 * 卡面「AI 語音」（tts_voicepeak 計畫書 §4.8）：顯示要念的文字 → 選角色（預設角色先選好）→ 生成 → 試聽 →
 * 存進卡片（`add_audio`，說話者是角色名，有內建頭像就帶上）。生成的音檔先放在後端暫存區，按「存進卡片」才寫進 Anki。
 * The card face's AI voice: pick a voice, generate, listen, then save with `add_audio`.
 * @returns 對話框 JSX。Dialog JSX.
 */
export function TtsAudioDialog({ handlerName, noteId, fieldName, index, onClose }: TtsAudioDialogProps) {
  const choice = useQuery({
    queryKey: ['tts-choice', handlerName, noteId, fieldName, index],
    queryFn: () => FluencyTidesAPI.getTtsChoice(handlerName, noteId, fieldName, index),
    // 後端已經依語音服務的性質重試過；這裡再重試只會讓「服務沒開」更晚才顯示
    retry: false,
    staleTime: 0,
  })
  const [voice, setVoice] = useState('')
  const [clip, setClip] = useState<TtsClip | null>(null)
  const generate = useMutation({
    mutationFn: (voiceId: string) =>
      FluencyTidesAPI.synthesizeTts(handlerName, noteId, { field_name: fieldName, index, voice: voiceId }),
    onSuccess: setClip,
  })
  const save = useNoteAction(() => onClose())
  const previewUrl = useStagedAudioUrl(clip?.filename ?? null)

  useEffect(() => {
    if (choice.data && !voice) setVoice(choice.data.default_voice)
  }, [choice.data, voice])

  const busy = generate.isPending || save.isPending
  const onGenerate = () => {
    if (!voice || busy) return
    setClip(null)
    generate.mutate(voice)
  }
  const onSave = () => {
    if (!clip || busy) return
    save.mutate({
      handlerName,
      noteId,
      action: 'add_audio',
      params: { field_name: fieldName, index, audio: clip.filename, speaker: clip.speaker, avatar: clip.avatar },
      label: '存進卡片',
      success: `已加上 AI 語音（${clip.speaker}）`,
    })
  }
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    event.stopPropagation()
    if (event.key === 'Escape' && !busy) onClose()
  }

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/50 backdrop-blur-sm p-4" onKeyDown={onKeyDown}>
      <div role="dialog" aria-modal="true" aria-label="AI 語音"
        className="bg-background border shadow-lg rounded-xl w-full max-w-lg max-h-[90vh] flex flex-col">
        <div className="flex items-center justify-between border-b px-5 py-3">
          <h3 className="text-lg font-semibold">AI 語音</h3>
          <button onClick={onClose} aria-label="關閉" disabled={busy}
            className="rounded-full p-2 hover:bg-slate-100 dark:hover:bg-slate-800">
            <X className="h-5 w-5 text-muted-foreground" />
          </button>
        </div>
        <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4">
          {choice.isPending && (
            <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />讀取卡片與角色中…
            </p>
          )}
          {choice.error !== null && (
            <p role="alert" className="text-sm text-destructive">{describeApiError(choice.error).message}</p>
          )}
          {choice.data && (
            <>
              <div className="space-y-1">
                <p className="text-sm font-medium">要念的文字（{LANGUAGE_NAMES[choice.data.language] ?? choice.data.language}）</p>
                <blockquote className="max-h-40 overflow-y-auto whitespace-pre-wrap rounded-md border bg-muted/40 px-3 py-2 text-sm">
                  {choice.data.text}
                </blockquote>
              </div>
              <div className="space-y-1">
                <label htmlFor="tts-voice" className="text-sm font-medium">角色</label>
                <select
                  id="tts-voice"
                  className={`flex h-9 w-full rounded-md border border-input bg-background px-2 text-sm ${FIELD_FOCUS}`}
                  value={voice}
                  disabled={busy}
                  onChange={(event) => setVoice(event.target.value)}
                >
                  {choice.data.voices.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}{item.id === choice.data.default_voice ? '（預設）' : ''}
                    </option>
                  ))}
                </select>
              </div>
              {generate.isPending && (
                <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
                  <Loader2 className="h-4 w-4 animate-spin" />生成中…（一句通常十幾秒，語音服務排隊時會更久）
                </p>
              )}
              {generate.error !== null && !generate.isPending && (
                <p role="alert" className="text-sm text-destructive">{describeApiError(generate.error).message}</p>
              )}
              {clip && (
                <div className="space-y-1">
                  <p className="text-sm font-medium">試聽（{clip.speaker}）</p>
                  {previewUrl ? (
                    <audio controls src={previewUrl} className="w-full" aria-label={`試聽 ${clip.speaker}`} />
                  ) : (
                    <span className="block h-10 w-full animate-pulse rounded bg-primary/10" aria-hidden="true" />
                  )}
                </div>
              )}
            </>
          )}
        </div>
        <div className="flex items-center justify-end gap-2 border-t px-5 py-3">
          <Button variant="outline" onClick={onClose} disabled={busy}>取消</Button>
          {choice.data && (
            <Button variant={clip ? 'outline' : 'default'} onClick={onGenerate} disabled={!voice || busy}>
              {generate.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Sparkles className="mr-2 h-4 w-4" />}
              {clip ? '重新生成' : '生成'}
            </Button>
          )}
          {clip && (
            <Button onClick={onSave} disabled={busy}>
              {save.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              {save.isPending ? '寫入並同步中…' : '存進卡片'}
            </Button>
          )}
        </div>
      </div>
    </div>
  )
}

/**
 * 暫存區音檔的播放網址（經 API 讀成 Blob，帶認證）；檔名換掉或卸載時釋放。
 * An object URL for a staged clip, read through the API with authentication.
 * @param filename - 暫存區的檔名；null 時沒有網址。The staged name, or null.
 * @returns 網址；還沒讀到時為 null。The URL, or null while loading.
 */
function useStagedAudioUrl(filename: string | null): string | null {
  const { data } = useQuery({
    queryKey: ['staged-media', filename],
    queryFn: () => FluencyTidesAPI.getStagedMedia(filename as string),
    enabled: filename !== null,
    staleTime: Infinity,
  })
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => {
    if (!data || filename === null) {
      setUrl(null)
      return
    }
    const objectUrl = URL.createObjectURL(data)
    setUrl(objectUrl)
    return () => URL.revokeObjectURL(objectUrl)
  }, [data, filename])
  return url
}
