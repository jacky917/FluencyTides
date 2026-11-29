import { useEffect, useRef } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Loader2, MessageCircle, RefreshCw } from 'lucide-react'
import { FluencyTidesAPI } from '../../api/client'
import { describeApiError, retryTransient } from '../../lib/apiError'
import { fieldValues } from '../../lib/cardFields'
import { findToggle, insightSections } from '../../lib/noteActions'
import { PERSON_FILL_HANDLER } from '../../lib/personFill'
import { Button } from '../ui/button'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '../ui/sheet'
import { CardToggleButton } from './CardToggleButton'

/** {@link PersonTopicsDialog} 的 props。Props of {@link PersonTopicsDialog}. */
interface PersonTopicsDialogProps {
  /** 人脈卡的筆記 ID；null 時關閉。The person's note ID, or null when closed. */
  noteId: number | null
  onClose: () => void
}

/**
 * 人脈卡的「AI 分析與話題」（F7）：打開就請 LLM 分析（約半分鐘），顯示分析與 3–5 個話題，可以「再想一次」。
 * 內文遮不遮名字是卡面開關 `text_unmasked`（和 TG 共用），下次分析時生效。只讀不寫卡片內容。
 * The person card's "AI insight and topics" dialog.
 * @returns 對話框 JSX。Dialog JSX.
 */
export function PersonTopicsDialog({ noteId, onClose }: PersonTopicsDialogProps) {
  const open = noteId !== null
  const { data: note } = useQuery({
    queryKey: ['note', noteId],
    queryFn: () => FluencyTidesAPI.getNote(noteId!),
    enabled: open,
    retry: retryTransient,
  })
  const suggest = useMutation({ mutationFn: (id: number) => FluencyTidesAPI.suggestPersonTopics(id) })
  const { mutate, reset } = suggest

  // 打開（或換一個人）就開始分析，同一個人只自動分析一次（開發模式的 StrictMode 會把 effect 跑兩次，
  // 不能因此呼叫兩次 LLM）；關閉時清掉上一次的結果
  const started = useRef<number | null>(null)
  useEffect(() => {
    if (noteId === null) {
      started.current = null
      reset()
    } else if (started.current !== noteId) {
      started.current = noteId
      mutate(noteId)
    }
  }, [noteId, mutate, reset])

  const name = note ? fieldValues(note).Display_Name?.trim() : ''
  const unmasked = findToggle(note, 'text_unmasked')
  const result = suggest.data
  const error = suggest.error ? describeApiError(suggest.error) : null

  return (
    <Sheet open={open} onOpenChange={(next) => !next && onClose()}>
      <SheetContent side="right" className="w-full gap-0 overflow-y-auto p-0 sm:max-w-xl">
        <SheetHeader className="border-b px-4 py-3 pr-12">
          <SheetTitle className="flex items-center gap-2">
            <MessageCircle className="h-4 w-4" />
            AI 分析與話題
          </SheetTitle>
          <SheetDescription>以諮商師的角度分析{name || '這個人'}，推薦見面時可以聊的話題。名字遮起來送出，回來再換回。</SheetDescription>
        </SheetHeader>
        <div className="space-y-4 px-4 py-4 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="outline" disabled={!open || suggest.isPending} onClick={() => noteId !== null && mutate(noteId)}>
              {suggest.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
              再想一次
            </Button>
            {unmasked && noteId !== null && (
              <>
                <span className="text-xs text-muted-foreground">
                  內文名字：{unmasked.on ? '不遮' : '遮（預設）'}
                </span>
                <CardToggleButton
                  handlerName={PERSON_FILL_HANDLER}
                  noteId={noteId}
                  toggle={unmasked}
                  actions={{ turnOn: '改成不遮（下次分析生效）', turnOff: '改成遮（下次分析生效）' }}
                />
              </>
            )}
          </div>
          {suggest.isPending && (
            <p role="status" className="flex items-center gap-2 text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
              分析中…（約需半分鐘）
            </p>
          )}
          {error && !suggest.isPending && (
            <div role="alert" className="space-y-1 rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2">
              <p className="font-semibold text-destructive">分析失敗</p>
              <p className="[overflow-wrap:anywhere]">{error.message}</p>
              <p className="text-xs text-muted-foreground">
                {error.status === 500 ? '系統錯誤（提示詞模板），重試也沒有用，請通知管理員。' : '可以按「再想一次」；一直失敗的話，到工具設定替「人脈卡：分析與想話題」換一個模型。'}
              </p>
            </div>
          )}
          {result && !suggest.isPending && (
            <>
              <section className="space-y-2">
                <h3 className="font-semibold">{name || '這個人'} 是個怎樣的人</h3>
                <p className="whitespace-pre-line">{result.insight.portrait}</p>
                {insightSections(result.insight).map((section) => (
                  <p key={section.label} className="whitespace-pre-line">
                    <span className="font-semibold">{section.label}</span>：{section.text}
                  </p>
                ))}
              </section>
              <section className="space-y-2">
                <h3 className="font-semibold">可以聊的話題</h3>
                <ol className="space-y-3">
                  {result.topics.map((topic, index) => (
                    <li key={index} className="space-y-1 rounded-md border bg-muted/20 p-2">
                      <p className="font-medium">{index + 1}. {topic.title}</p>
                      {topic.why.trim() && <p className="text-xs italic text-muted-foreground">{topic.why}</p>}
                      {topic.opener.trim() && <p>「{topic.opener}」</p>}
                    </li>
                  ))}
                </ol>
              </section>
            </>
          )}
        </div>
      </SheetContent>
    </Sheet>
  )
}
