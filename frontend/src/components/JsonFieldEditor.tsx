import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useMutation } from '@tanstack/react-query'
import { ArrowDown, ArrowUp, ArrowUpDown, Loader2, Plus, Trash2 } from 'lucide-react'
import { toast } from 'sonner'
import { FluencyTidesAPI } from '../api/client'
import { useLongPress } from '../hooks/useLongPress'
import { describeApiError, failureTitle, isBackendError } from '../lib/apiError'
import { canReorder, firstSortableSegment, reorderMode, segmentGroups } from '../lib/listReorder'
import { jsonSectionId } from '../lib/noteActions'
import { inputValue, itemErrors, itemFields, itemSummary, newItem, type ItemField } from '../lib/jsonItemForm'
import type { JsonFieldSpec, JsonFieldState } from '../types/api'
import { ListReorder } from './ListReorder'
import { Button } from './ui/button'
import { Input } from './ui/input'
import { FIELD_FOCUS } from '../lib/interactionStyles'

/** {@link JsonFieldEditor} 的 props。Props of {@link JsonFieldEditor}. */
interface JsonFieldEditorProps {
  handlerName: string
  noteId: number
  /** JSON 欄位名稱。The field. */
  field: string
  spec: JsonFieldSpec
  /** 讀取時的內容與版本。The content and version read. */
  state: JsonFieldState
  /** 能不能編輯（權限）；不能時唯讀並顯示原因。Whether editing is allowed. */
  canEdit: boolean
  /** 不能編輯的原因。Why editing is unavailable. */
  notice?: string | null
  /** 存好之後（重新整理卡片與筆記）。Called after saving. */
  onSaved: () => void
  /** 衝突時重新載入筆記。Reloads the note after a conflict. */
  onReload: () => void
  /** 有未儲存的修改時通知外層（關閉彈窗前提醒）。Reports unsaved changes. */
  onDirtyChange?: (field: string, dirty: boolean) => void
  /** 要標出並捲到的那一筆（卡面連結指的，見 `locateItem`）。The item to highlight and scroll to. */
  highlightIndex?: number | null
  /** 打開時新增一筆並捲過去（卡面的「＋」）。Adds an item when opened. */
  addOnOpen?: boolean
  /**
   * 每一筆的操作（例如人脈卡的選單）：`dirty` 時表示清單有未儲存的修改，`onEdit` 跳到那一筆的輸入框（`focus` 是鍵，
   * 省略時是第一個），`onReorder` 進入排序模式（清單不能排序時沒有）。
   * Per-item actions; `onEdit` focuses one of the item's inputs, `onReorder` enters reorder mode.
   */
  renderItemMenu?: (args: {
    index: number
    dirty: boolean
    highlighted: boolean
    onEdit: (focus?: string) => void
    onReorder?: () => void
  }) => ReactNode
  /**
   * 這個編輯視窗別處有未儲存的修改（其他欄位、其他清單）時的說明：排序每移一次就把整張筆記換成回應，那些修改會被
   * 蓋掉，所以這時不能進排序模式，已經在排序模式時把手也停用。
   * Why reordering is blocked by unsaved edits elsewhere in the dialog.
   */
  reorderBlockedReason?: string | null
}

/** 排序模式：正在排哪一段，以及從哪一筆進來的（指紋；移動後序號會變）。Reorder mode in progress. */
interface Sorting {
  segment: string
  fingerprint: string | null
}

const TEXTAREA_CLASS =
  'flex min-h-[64px] w-full rounded-md border border-input bg-background px-3 py-2 text-sm read-only:bg-muted/40 ' + FIELD_FOCUS

/** 所有物件項目都當成可編輯的 dict；不是物件的（壞資料）保留原樣但不能編輯。Items as editable records. */
function asRecords(items: unknown[]): Record<string, unknown>[] {
  return items.map((item) => (item && typeof item === 'object' && !Array.isArray(item) ? { ...(item as object) } : { value: item }))
}

/**
 * 一個 JSON 欄位的清單編輯：每一筆是一張小表單，可新增、刪除、調整順序，按「儲存」時才整欄送出
 * （json_field_editor 計畫 D5）。別處改過（409）時提示重新載入；某一筆格式不對（422）時把錯誤標在
 * 那一筆的欄位旁。
 * 調整順序依 `spec.reorder`（person_list_reorder 計畫書 D5）：`manual` 是上移、下移（和整欄一起儲存）；
 * `segmented` 改用排序模式（標題列的「調整順序」、長按一筆的標題、選單的「調整順序」進入，每次放開就寫入）；
 * `fixed` 是卡面自己排，沒有調順序的按鈕。
 * Edits one JSON field as a list of small forms, saved as a whole.
 * @returns 區塊 JSX。Section JSX.
 */
export function JsonFieldEditor({
  handlerName,
  noteId,
  field,
  spec,
  state,
  canEdit,
  notice,
  onSaved,
  onReload,
  onDirtyChange,
  highlightIndex = null,
  addOnOpen = false,
  renderItemMenu,
  reorderBlockedReason = null,
}: JsonFieldEditorProps) {
  const fields = useMemo(() => itemFields(spec.item_schema), [spec.item_schema])
  const [items, setItems] = useState<Record<string, unknown>[]>(() => asRecords(state.items))
  const [version, setVersion] = useState(state.version)
  const [dirty, setDirty] = useState(false)
  const [errors, setErrors] = useState<Map<number, Map<string, string>>>(new Map())
  const [conflict, setConflict] = useState(false)

  // 卡面的「＋」（addOnOpen）：還沒存或放棄之前，每次回到讀取時的內容都在最後接上那一筆新的。放在這裡而不是
  // 另一個只跑一次的 effect：開發模式 StrictMode 會把 effect 跑兩次、筆記重新讀取也會再回到讀取時的內容，
  // 都會把另外加的那一筆蓋掉
  const addPending = useRef(addOnOpen)
  const editableState = canEdit && state.error === null
  const [highlight, setHighlight] = useState<number | null>(highlightIndex)

  // 回到讀取時的內容。重新載入時若伺服器的資料沒變，react-query 會沿用同一個物件、下面的 effect 不會再跑，
  // 所以「放棄修改」要自己呼叫它，不能只靠重新載入
  const resetToState = useCallback(() => {
    const adding = addPending.current && editableState
    setItems([...asRecords(state.items), ...(adding ? [newItem(spec.item_schema)] : [])])
    setVersion(state.version)
    setDirty(adding)
    setErrors(new Map())
    setConflict(false)
    if (adding) setHighlight(state.items.length)
  }, [state.items, state.version, editableState, spec.item_schema])
  const discard = () => {
    addPending.current = false
    resetToState()
  }

  // 讀到新的版本（重新載入、別處寫入後重新整理）時換成新的內容
  useEffect(resetToState, [resetToState])

  useEffect(() => onDirtyChange?.(field, dirty), [field, dirty, onDirtyChange])

  // 卡面連結指的那一筆（或新增的那一筆）：捲過去並標出
  const listRef = useRef<HTMLOListElement>(null)
  useEffect(() => {
    if (highlightIndex !== null) setHighlight(highlightIndex)
  }, [highlightIndex])
  useEffect(() => {
    if (highlight === null) return
    const row = listRef.current?.children[highlight]
    if (row instanceof HTMLElement) row.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }, [highlight, items.length])
  const focusItem = (index: number, key?: string) => {
    setHighlight(index)
    const byKey = key ? document.getElementById(`json-${field}-${index}-${key}`) : null
    // 「改時間」的鍵來自後端的 time_keys：對不上表單的欄位時記下來，改聚焦第一個
    if (key && !byKey) console.warn(`[JsonFieldEditor] ${field} 第 ${index + 1} 筆沒有 ${key} 的輸入框，改聚焦第一個`)
    const first = fields[0] ? document.getElementById(`json-${field}-${index}-${fields[0].key}`) : null
    ;(byKey ?? first)?.focus()
  }

  const editable = canEdit && state.error === null
  const mode = reorderMode(spec)
  const sortable = canReorder(spec, state, canEdit)
  const [sorting, setSorting] = useState<Sorting | null>(null)
  // 清單壞了、不能編輯了（權限變了）時離開排序模式
  useEffect(() => {
    if (!sortable) setSorting(null)
  }, [sortable])
  const headerSegment = sortable ? firstSortableSegment(segmentGroups(spec, state).groups) : null
  const startSort = (index?: number) => {
    if (dirty) {
      toast.info('先儲存或放棄這個清單的修改，再調整順序')
      return
    }
    if (reorderBlockedReason) {
      toast.info(`${reorderBlockedReason}，再調整順序`)
      return
    }
    const segment = index === undefined ? headerSegment : (state.segments?.[index] ?? null)
    if (segment === null) {
      toast.info('這一筆不能調整順序', { description: '它的格式不對，不屬於卡面的任何一段，請先修正。' })
      return
    }
    setSorting({ segment, fingerprint: index === undefined ? null : (state.fingerprints[index] ?? null) })
  }
  // 排序模式的每一列：已儲存清單（state.items）那一筆的摘要
  const savedItemLabel = (index: number) => {
    const item = state.items[index]
    const record = item && typeof item === 'object' && !Array.isArray(item) ? (item as Record<string, unknown>) : null
    return record ? itemSummary(record, fields) || '（沒有內容）' : String(item)
  }
  const change = (next: Record<string, unknown>[]) => {
    setItems(next)
    setDirty(true)
    setErrors(new Map())
  }
  const setValue = (index: number, key: string, value: unknown) =>
    change(items.map((item, i) => (i === index ? { ...item, [key]: value } : item)))
  const move = (index: number, offset: number) => {
    const next = [...items]
    const [moved] = next.splice(index, 1)
    next.splice(index + offset, 0, moved)
    change(next)
  }

  const save = useMutation({
    mutationFn: () => FluencyTidesAPI.updateJsonField(handlerName, noteId, field, items, version),
    onSuccess: (result) => {
      addPending.current = false
      setItems(asRecords(result.items))
      setVersion(result.version)
      setDirty(false)
      toast.success(`已儲存${spec.title}`)
      if (result.sync_warning) toast.warning('同步 AnkiWeb 失敗', { description: result.sync_warning })
      onSaved()
    },
    onError: (err) => {
      const info = describeApiError(err)
      if (info.status === 409) {
        setConflict(true)
        return
      }
      const detail = (err as { response?: { data?: { detail?: unknown } } }).response?.data?.detail
      const mapped = info.status === 422 ? itemErrors(detail) : new Map<number, Map<string, string>>()
      setErrors(mapped)
      if (!isBackendError(err) && info.status !== 422) console.error(`[JsonFieldEditor] 儲存${spec.title}失敗`, err)
      toast.error(failureTitle(info.status, `儲存${spec.title}`, info.kind), {
        description: mapped.size > 0 ? '有幾筆格式不對，已標在欄位旁。' : info.message,
      })
    },
  })

  return (
    <section id={jsonSectionId(field)} className="space-y-2 rounded-md border p-3" aria-label={spec.title}>
      <div className="flex items-center gap-2">
        <h3 className="text-sm font-semibold">{spec.title}</h3>
        <span className="text-xs text-muted-foreground">
          {items.length} 筆 · {field}
        </span>
        {dirty && <span className="text-xs font-medium text-amber-600">未儲存</span>}
        {headerSegment !== null && !sorting && (
          <Button
            size="sm"
            variant="outline"
            className="ml-auto h-7 px-2"
            onClick={() => startSort()}
            disabled={save.isPending || dirty || Boolean(reorderBlockedReason)}
            title={dirty ? '先儲存或放棄這個清單的修改' : (reorderBlockedReason ?? '拖動調整卡面上的順序')}
          >
            <ArrowUpDown className="h-3.5 w-3.5" />
            調整順序
          </Button>
        )}
        {editable && !sorting && (
          <Button
            size="sm"
            variant="outline"
            className={`${headerSegment !== null ? '' : 'ml-auto '}h-7 px-2`}
            onClick={() => change([...items, newItem(spec.item_schema)])}
            disabled={save.isPending}
          >
            <Plus className="h-3.5 w-3.5" />
            新增
          </Button>
        )}
      </div>

      {state.error !== null && (
        <p role="alert" className="text-sm text-destructive">
          這一欄的資料格式壞了，暫時不能編輯：{state.error}
        </p>
      )}
      {!canEdit && notice && <p className="text-xs text-muted-foreground">{notice}</p>}
      {conflict && (
        <div role="alert" className="flex flex-wrap items-center gap-2 rounded-md border border-amber-500/50 bg-amber-500/10 px-3 py-2 text-sm text-amber-900">
          <span className="flex-1">這一欄在別處被改過（TG、Anki 或另一個分頁），請重新載入後再改。</span>
          <Button size="sm" variant="outline" onClick={onReload}>
            重新載入（放棄這裡的修改）
          </Button>
        </div>
      )}

      {sorting && (
        <ListReorder
          handlerName={handlerName}
          noteId={noteId}
          field={field}
          spec={spec}
          state={state}
          segment={sorting.segment}
          onSegmentChange={(segment) => setSorting({ segment, fingerprint: null })}
          onDone={() => {
            // 回到表單時標出進來的那一筆（它現在的位置）
            const index = sorting.fingerprint === null ? -1 : state.fingerprints.indexOf(sorting.fingerprint)
            setSorting(null)
            if (index >= 0) setHighlight(index)
          }}
          label={savedItemLabel}
          focusFingerprint={sorting.fingerprint}
          blockedReason={reorderBlockedReason}
        />
      )}
      {!sorting && items.length === 0 && <p className="text-xs text-muted-foreground">還沒有資料。</p>}
      <ol ref={listRef} className={`space-y-2 ${sorting ? 'hidden' : ''}`}>
        {items.map((item, index) => {
          const itemError = errors.get(index)
          return (
            <li
              key={index}
              className={`rounded-md border bg-muted/20 p-2 ${highlight === index ? 'ring-2 ring-primary' : ''}`}
              aria-current={highlight === index ? 'true' : undefined}
            >
              <div className="mb-2 flex flex-wrap items-center gap-1">
                <LongPressArea
                  // 分段排序的清單長按一筆的標題進入排序模式（還沒存的新項目不行：它還沒有段）
                  onLongPress={sortable && index < state.items.length ? () => startSort(index) : undefined}
                  className="min-w-0 flex-1 truncate text-xs font-medium text-muted-foreground"
                >
                  {index + 1}. {itemSummary(item, fields) || '（新的一筆）'}
                </LongPressArea>
                {renderItemMenu && index < state.items.length && renderItemMenu({
                  index,
                  dirty,
                  highlighted: highlight === index,
                  onEdit: (key) => focusItem(index, key),
                  onReorder: sortable ? () => startSort(index) : undefined,
                })}
                {editable && (
                  <>
                    {mode === 'manual' && (
                      <>
                        <Button size="icon" variant="ghost" className="h-7 w-7" aria-label="上移" disabled={index === 0}
                          onClick={() => move(index, -1)}>
                          <ArrowUp className="h-3.5 w-3.5" />
                        </Button>
                        <Button size="icon" variant="ghost" className="h-7 w-7" aria-label="下移"
                          disabled={index === items.length - 1} onClick={() => move(index, 1)}>
                          <ArrowDown className="h-3.5 w-3.5" />
                        </Button>
                      </>
                    )}
                    <Button size="icon" variant="ghost" className="h-7 w-7 text-destructive" aria-label="刪除這一筆"
                      onClick={() => change(items.filter((_, i) => i !== index))}>
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                  </>
                )}
              </div>
              {itemError?.get('_') && <p className="mb-1 text-xs text-destructive">{itemError.get('_')}</p>}
              <div className="grid gap-2 sm:grid-cols-2">
                {fields.map((f) => (
                  <ItemInput
                    key={f.key}
                    id={`json-${field}-${index}-${f.key}`}
                    field={f}
                    value={item[f.key]}
                    readOnly={!editable}
                    error={itemError?.get(f.key)}
                    onChange={(value) => setValue(index, f.key, value)}
                  />
                ))}
              </div>
            </li>
          )
        })}
      </ol>

      {editable && dirty && !sorting && (
        <div className="flex justify-end gap-2">
          <Button size="sm" variant="outline" onClick={discard} disabled={save.isPending}>
            放棄修改
          </Button>
          <Button size="sm" onClick={() => save.mutate()} disabled={save.isPending}>
            {save.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
            {save.isPending ? '儲存並同步中…' : `儲存${spec.title}`}
          </Button>
        </div>
      )}
    </section>
  )
}

/**
 * 長按會觸發 `onLongPress` 的一段文字（沒給 `onLongPress` 時就是一般的文字）；長按時不選取文字、不跳出手機的選單。
 * Text that fires `onLongPress` on a long press.
 */
function LongPressArea({ onLongPress, className, children }: { onLongPress?: () => void; className: string; children: ReactNode }) {
  const handlers = useLongPress(onLongPress)
  if (!onLongPress) return <span className={className}>{children}</span>
  return (
    <span className={`${className} cursor-default select-none [-webkit-touch-callout:none]`} title="長按調整順序" {...handlers}>
      {children}
    </span>
  )
}

/** 一個欄位的輸入框。One field's control. */
function ItemInput({
  id,
  field,
  value,
  readOnly,
  error,
  onChange,
}: {
  id: string
  field: ItemField
  value: unknown
  readOnly: boolean
  error?: string
  onChange: (value: unknown) => void
}) {
  const wide = field.kind === 'textarea' ? 'sm:col-span-2' : ''
  const text = value === null || value === undefined ? '' : String(value)
  return (
    <div className={`space-y-1 ${wide}`}>
      <label htmlFor={id} className="text-xs font-medium">
        {field.title}
        {field.required && <span className="ml-0.5 text-destructive">*</span>}
      </label>
      {field.kind === 'select' ? (
        <select
          id={id}
          className={`flex h-9 w-full rounded-md border border-input bg-background px-2 text-sm disabled:bg-muted/40 ${FIELD_FOCUS}`}
          value={text}
          disabled={readOnly}
          onChange={(e) => onChange(e.target.value)}
        >
          {field.options?.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      ) : field.kind === 'boolean' ? (
        <div className="flex h-9 items-center">
          <input
            id={id}
            type="checkbox"
            className="h-4 w-4"
            checked={Boolean(value)}
            disabled={readOnly}
            onChange={(e) => onChange(e.target.checked)}
          />
        </div>
      ) : field.kind === 'textarea' ? (
        <textarea
          id={id}
          className={TEXTAREA_CLASS}
          value={text}
          readOnly={readOnly}
          onChange={(e) => onChange(inputValue(field, e.target.value))}
        />
      ) : (
        <Input
          id={id}
          inputMode={field.kind === 'number' ? 'numeric' : undefined}
          value={text}
          readOnly={readOnly}
          className="h-9 read-only:bg-muted/40"
          onChange={(e) => onChange(inputValue(field, e.target.value))}
        />
      )}
      {error && <p className="text-xs text-destructive">{error}</p>}
    </div>
  )
}
