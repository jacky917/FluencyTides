import { useEffect, useState, type KeyboardEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Loader2, X } from 'lucide-react'
import { FluencyTidesAPI } from '../../api/client'
import { useNoteAction } from '../../hooks/useNoteAction'
import { retryTransient } from '../../lib/apiError'
import { FIELD_FOCUS } from '../../lib/interactionStyles'
import { mediaFieldState } from '../../lib/mediaUpload'
import type { AudioTarget } from '../../lib/noteActions'
import { cn } from '../../lib/utils'
import type { AvatarInfo } from '../../types/api'
import { MediaField } from '../shared/MediaField'
import { Button } from '../ui/button'
import { Input } from '../ui/input'

/** {@link AddAudioDialog} 的 props。Props of {@link AddAudioDialog}. */
interface AddAudioDialogProps {
  handlerName: string
  noteId: number
  /** 能加音檔的位置（`audioTargets`）。Where audio can go. */
  targets: AudioTarget[]
  /** 一開始選的位置；省略時是第一個。The target chosen at first. */
  initialTarget?: string
  onClose: () => void
}

/** 頭像的選法：不用、內建頭像、上傳的圖片。How the avatar is chosen. */
type AvatarChoice = { kind: 'none' } | { kind: 'built-in'; filename: string } | { kind: 'upload'; filename: string }

/**
 * 口說卡加一個音檔（F5）：選位置、上傳音檔（`MediaField`，只收檔案，網頁的麥克風留給發音評分）、選頭像
 * （內建頭像或上傳圖片）、輸入說話者，送出 `add_audio`。上傳的檔案在動作成功時才存進 Anki。
 * Adds one audio clip to a speaking card.
 * @returns 對話框 JSX。Dialog JSX.
 */
export function AddAudioDialog({ handlerName, noteId, targets, initialTarget, onClose }: AddAudioDialogProps) {
  const [targetKey, setTargetKey] = useState(initialTarget ?? targets[0]?.key ?? '')
  const [audio, setAudio] = useState('')
  const [avatar, setAvatar] = useState<AvatarChoice>({ kind: 'none' })
  const [speaker, setSpeaker] = useState('')
  const [busy, setBusy] = useState<Record<string, string>>({})
  const { data: avatars, error: avatarsError } = useQuery({
    queryKey: ['avatars'],
    queryFn: FluencyTidesAPI.listAvatars,
    retry: retryTransient,
  })
  const run = useNoteAction(() => onClose())
  const target = targets.find((item) => item.key === targetKey)
  const busyReason = Object.values(busy)[0] ?? null
  const canSubmit = Boolean(target && audio && busyReason === null && !run.isPending)

  const setBusyReason = (part: string) => (reason: string | null) =>
    setBusy((prev) => {
      const next = { ...prev }
      if (reason === null) delete next[part]
      else next[part] = reason
      return next
    })
  const chooseBuiltIn = (item: AvatarInfo) => {
    setAvatar({ kind: 'built-in', filename: item.filename })
    // 和 TG 一樣：選了內建頭像，說話者預設是它的名字
    if (!speaker.trim()) setSpeaker(item.speaker)
  }
  const submit = () => {
    if (!target) return
    run.mutate({
      handlerName,
      noteId,
      action: 'add_audio',
      params: {
        field_name: target.field_name,
        index: target.index,
        audio,
        speaker: speaker.trim(),
        avatar: avatar.kind === 'none' ? '' : avatar.filename,
      },
      label: '加音檔',
      success: '已加上音檔',
    })
  }
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    event.stopPropagation()
    if (event.key === 'Escape' && !run.isPending) onClose()
  }

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/50 backdrop-blur-sm p-4" onKeyDown={onKeyDown}>
      <div role="dialog" aria-modal="true" aria-label="加音檔"
        className="bg-background border shadow-lg rounded-xl w-full max-w-lg max-h-[90vh] flex flex-col">
        <div className="flex items-center justify-between border-b px-5 py-3">
          <h3 className="text-lg font-semibold">加音檔</h3>
          <button onClick={onClose} aria-label="關閉" disabled={run.isPending}
            className="rounded-full p-2 hover:bg-slate-100 dark:hover:bg-slate-800">
            <X className="h-5 w-5 text-muted-foreground" />
          </button>
        </div>
        <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4">
          <div className="space-y-1">
            <label htmlFor="add-audio-target" className="text-sm font-medium">加到哪裡</label>
            <select
              id="add-audio-target"
              className={`flex h-9 w-full rounded-md border border-input bg-background px-2 text-sm ${FIELD_FOCUS}`}
              value={targetKey}
              disabled={run.isPending}
              onChange={(event) => setTargetKey(event.target.value)}
            >
              {targets.map((item) => (
                <option key={item.key} value={item.key}>{item.label}</option>
              ))}
            </select>
          </div>
          <MediaField
            id="add-audio-file"
            kind="audio"
            label="音檔"
            required
            description="上傳現成的音檔"
            recordable={false}
            state={mediaFieldState('audio', '', audio)}
            disabled={run.isPending}
            onUploaded={setAudio}
            onClear={() => setAudio('')}
            onBusyChange={setBusyReason('audio')}
          />
          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">頭像</legend>
            <div className="flex flex-wrap gap-2">
              <AvatarOption selected={avatar.kind === 'none'} label="不用頭像" disabled={run.isPending}
                onSelect={() => setAvatar({ kind: 'none' })} />
              {(avatars ?? []).map((item) => (
                <AvatarOption
                  key={item.filename}
                  filename={item.filename}
                  label={item.speaker}
                  selected={avatar.kind === 'built-in' && avatar.filename === item.filename}
                  disabled={run.isPending}
                  onSelect={() => chooseBuiltIn(item)}
                />
              ))}
            </div>
            {avatarsError !== null && <p className="text-xs text-destructive">讀不到內建頭像，可以上傳自己的圖片。</p>}
            <MediaField
              id="add-audio-avatar"
              kind="image"
              label="或上傳圖片當頭像"
              state={mediaFieldState('image', '', avatar.kind === 'upload' ? avatar.filename : '')}
              disabled={run.isPending}
              onUploaded={(filename) => setAvatar({ kind: 'upload', filename })}
              onClear={() => setAvatar({ kind: 'none' })}
              onBusyChange={setBusyReason('avatar')}
            />
          </fieldset>
          <div className="space-y-1">
            <label htmlFor="add-audio-speaker" className="text-sm font-medium">說話者</label>
            <Input id="add-audio-speaker" value={speaker} maxLength={200} placeholder="空白時是 User"
              disabled={run.isPending} onChange={(event) => setSpeaker(event.target.value)} />
          </div>
        </div>
        <div className="flex items-center justify-end gap-2 border-t px-5 py-3">
          {busyReason !== null && <span role="status" className="text-xs text-muted-foreground">{busyReason}</span>}
          <Button variant="outline" onClick={onClose} disabled={run.isPending}>取消</Button>
          <Button onClick={submit} disabled={!canSubmit}>
            {run.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
            {run.isPending ? '寫入並同步中…' : '加上音檔'}
          </Button>
        </div>
      </div>
    </div>
  )
}

/** 一個頭像選項（內建頭像顯示圖片）。One avatar option. */
function AvatarOption({ filename, label, selected, disabled, onSelect }: {
  filename?: string
  label: string
  selected: boolean
  disabled: boolean
  onSelect: () => void
}) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      disabled={disabled}
      onClick={onSelect}
      className={cn(
        'flex w-20 flex-col items-center gap-1 rounded-md border p-1 text-xs disabled:opacity-50',
        selected ? 'border-primary ring-2 ring-primary' : 'hover:bg-accent',
      )}
    >
      {filename ? <AvatarImage filename={filename} /> : <span className="flex h-12 w-12 items-center justify-center text-muted-foreground">—</span>}
      <span className="w-full truncate" title={label}>{label}</span>
    </button>
  )
}

/** 內建頭像的圖（經 API 讀成 Blob，帶認證）。A built-in avatar image. */
function AvatarImage({ filename }: { filename: string }) {
  const { data } = useQuery({
    queryKey: ['avatar', filename],
    queryFn: () => FluencyTidesAPI.getAvatar(filename),
    staleTime: Infinity,
  })
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => {
    if (!data) return
    const objectUrl = URL.createObjectURL(data)
    setUrl(objectUrl)
    return () => URL.revokeObjectURL(objectUrl)
  }, [data])
  return url ? (
    <img src={url} alt="" className="h-12 w-12 rounded object-cover" />
  ) : (
    <span className="h-12 w-12 animate-pulse rounded bg-primary/10" aria-hidden="true" />
  )
}
