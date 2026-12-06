/**
 * FluencyTides API 客戶端模組。
 * FluencyTides API client module.
 *
 * 筆記的建、改、刪經 handler（`/handlers/{name}/notes/...`）；讀取任一筆記用通用的
 * `/notes/{note_id}`，它回傳負責的 handler 與權限，前端再依此組 handler 的網址
 * （handlers 計畫書 D5、§4）。
 * Writes go through a handler; the generic note read tells which handler
 * owns a note and what is allowed.
 */

import axios from 'axios';
import type {
  AnkiDeckInfo,
  GraphData,
  CardPage,
  CardView,
  CardRelationCreate,
  CreateDeckResponse,
  CreateNoteRequest,
  CreateNoteResponse,
  ServerDraft,
  ApplyFillResponse,
  FillProposal,
  DuplicateDecision,
  TagCount,
  DeleteNoteResponse,
  GenericNoteDetail,
  HandlerInfo,
  MediaUploadResponse,
  NoteDetail,
  SearchCondition,
  UpdateJsonResponse,
  UpdateNoteResponse,
  CapabilityRoute,
  CapabilityRoutesResponse,
  RouteDeleteResponse,
  RouteUpdate,
  RelationSyncResponse,
  DashboardResponse,
  DashboardSyncStatus,
  AvatarInfo,
  NoteActionResponse,
  PersonTopicsResult,
  TtsChoice,
  TtsClip,
  TtsStyleRecommendation,
  VoicePeakStyle,
} from '../types/api';
import { readErrorBody } from '../lib/apiError';
import { encodeRouteKey } from '../lib/capabilityRoutes';
import type { MediaKind } from '../lib/mediaUpload';

/**
 * Axios 實例，baseURL 對應後端 `/api/v1`。
 * Axios instance whose baseURL maps to the backend `/api/v1`.
 * Vite 的 proxy 會自動轉發到後端。
 * The Vite proxy automatically forwards requests to the backend.
 *
 * 認證設計（S009）：後端的 `/api/v1/*`（`/handlers`、`/relations`、`/cards`、`/anki-media`、
 * `/capability-routes` 等）需要 `X-API-Key`，
 * 但此處**刻意不設定**該 header——金鑰由 nginx 於反向代理層注入
 * （見 `frontend/nginx.conf.template`）。若改在前端帶金鑰，它會被打包進 JS
 * bundle，任何人開 DevTools 都看得到。請勿在此加入 API 金鑰。
 *
 * Auth design (S009): the backend's `/api/v1/*` endpoints require
 * `X-API-Key`, but this client deliberately does NOT set it — the key is
 * injected by nginx at the reverse-proxy layer (see
 * `frontend/nginx.conf.template`). Sending it from the frontend would bake
 * the secret into the JS bundle, visible in DevTools. Do not add the API key
 * here.
 */
const apiClient = axios.create({
  baseURL: '/api/v1',
  headers: {
    'Content-Type': 'application/json',
  },
});

/**
 * Response 攔截器：自動解包 `response.data`，
 * 並將後端的 ErrorResponse 結構（附上 HTTP 狀態碼 `status`）提取為 rejection payload。
 * 以 `responseType: 'blob'` 下載時錯誤的 body 也是 Blob，先讀成 JSON 才看得到 `error_code`。
 * Response interceptor: automatically unwraps `response.data`,
 * and extracts the backend ErrorResponse structure (plus the HTTP `status`)
 * as the rejection payload; Blob error bodies are parsed first.
 */
apiClient.interceptors.response.use(
  (response) => response.data,
  async (error) => {
    const data = (await readErrorBody(error.response?.data)) as { error_code?: string } | undefined;
    if (data?.error_code) {
      return Promise.reject({ ...data, status: error.response.status });
    }
    return Promise.reject(error);
  }
);

/**
 * FluencyTides 後端 API 的統一呼叫介面。
 * Unified call interface for the FluencyTides backend API.
 */
export const FluencyTidesAPI = {
  // ======================================================================
  // Handlers 與筆記
  // ======================================================================

  /**
   * 所有 handler、能力與建卡表單（依註冊順序）。
   * Every handler with its capabilities and create form.
   * @returns Handler 資訊陣列。Array of handler info objects.
   */
  listHandlers: (): Promise<HandlerInfo[]> =>
    apiClient.get('/handlers'),

  /**
   * 透過 handler 建卡；寫入後後端會同步 AnkiWeb 並等它完成才回應。
   * Creates notes through a handler; the backend syncs before responding.
   * @param handlerName - handler 名稱。Handler name.
   * @param body - 牌組、筆記類型與建立參數。Deck, note type and parameters.
   * @returns 建立的筆記 ID、實際的牌組與同步提醒。The created notes.
   */
  createNote: (handlerName: string, body: CreateNoteRequest): Promise<CreateNoteResponse> =>
    apiClient.post(`/handlers/${encodeURIComponent(handlerName)}/notes`, body),

  /**
   * 這種卡片用過的標籤與次數（依次數排序，不含系統標籤），給自動完成用。
   * Tags used by a handler's notes, most used first.
   * @param handlerName - handler 名稱。Handler name.
   * @returns 標籤與次數。Tags with counts.
   */
  listTags: (handlerName: string): Promise<TagCount[]> =>
    apiClient.get(`/handlers/${encodeURIComponent(handlerName)}/tags`),

  /**
   * 網頁預覽流程：開始在背景生成建卡草稿（不寫入 Anki），立刻回傳生成中的草稿。全站同一時間只有一份，
   * 已有草稿時回 409 `CREATE_SESSION_BUSY`，錯誤附上目前的草稿 `draft`。Anki 已有同一張卡時（外語糾錯）
   * 回 409 `DUPLICATE_FOUND`，錯誤附上舊卡 `duplicate`；使用者決定後帶 `duplicateDecision` 重送。
   * Starts generating a draft in the background; one draft site-wide.
   * @param handlerName - handler 名稱。Handler name.
   * @param params - 草稿輸入（依 `draft_schema`）。The draft input.
   * @param duplicateDecision - 看過舊卡後的決定；第一次送出時省略。The duplicate decision.
   * @returns 生成中的草稿。The generating draft.
   */
  startDraft: (
    handlerName: string,
    params: Record<string, unknown>,
    duplicateDecision?: DuplicateDecision,
  ): Promise<ServerDraft> =>
    apiClient.post(`/handlers/${encodeURIComponent(handlerName)}/drafts`, {
      params,
      duplicate_decision: duplicateDecision ?? null,
    }),

  /**
   * 網頁的「AI 整理」：開始在背景把一段描述整理成建議（不寫入 Anki），立刻回傳生成中的草稿。和預覽建卡共用
   * 全站一份草稿，已有草稿時回 409 `CREATE_SESSION_BUSY`（錯誤附上目前的草稿 `draft`）。
   * Starts organizing a description for "AI 整理"; shares the site-wide draft slot.
   * @param handlerName - handler 名稱（目前只有 `person_profile`）。Handler name.
   * @param body.text - 描述。The description.
   * @param body.noteId - 要補的卡；建新卡時省略。The card to add to.
   * @param body.deck - 建新卡的牌組。The deck of a new card.
   * @returns 生成中的草稿。The generating draft.
   */
  startFill: (
    handlerName: string,
    body: { text: string; noteId?: number | null; deck?: string | null },
  ): Promise<ServerDraft> =>
    apiClient.post(`/handlers/${encodeURIComponent(handlerName)}/fill`, {
      text: body.text,
      note_id: body.noteId ?? null,
      deck: body.deck ?? null,
    }),

  /**
   * 寫入「AI 整理」草稿裡勾選的建議：不合格的回報在 `errors`、其他照常寫入；勾選的都寫入了就結束草稿，
   * 否則回傳留著的草稿（記下新卡與已寫入的項目，再送一次只補寫剩下的）。
   * Writes the ticked proposals of an "AI 整理" draft.
   * @param draftId - 草稿 ID。The draft.
   * @param version - 草稿版本。The draft version.
   * @param proposals - 編輯後的全部建議（順序同草稿）。Every proposal, edited.
   * @param selected - 勾選的序號。The ticked indexes.
   * @returns 寫入的結果。What was written.
   */
  applyFill: (
    draftId: string,
    version: number,
    proposals: FillProposal[],
    selected: number[],
  ): Promise<ApplyFillResponse> =>
    apiClient.post(`/drafts/${encodeURIComponent(draftId)}/apply`, { version, proposals, selected }),

  /**
   * 目前的建卡草稿（全站最多一份）；沒有時為 null。
   * The current create draft, or null.
   * @returns 草稿或 null。The draft or null.
   */
  getCurrentDraft: (): Promise<ServerDraft | null> => apiClient.get('/drafts/current'),

  /**
   * 存網頁的編輯狀態；版本不符時回 409 `DRAFT_VERSION_CONFLICT`，錯誤附上最新的草稿。
   * Saves the web editing state; a stale version is a 409 with the latest draft.
   * @param draftId - 草稿 ID。The draft.
   * @param state - 編輯狀態。The editing state.
   * @param version - 讀到的版本。The version read.
   * @returns 存好的草稿。The saved draft.
   */
  saveDraftState: (draftId: string, state: Record<string, unknown>, version: number): Promise<ServerDraft> =>
    apiClient.patch(`/drafts/${encodeURIComponent(draftId)}`, { state, version }),

  /**
   * 生成失敗後重試；帶 `params` 就換成新的輸入。
   * Retries a failed draft, optionally with new input.
   * @param draftId - 草稿 ID。The draft.
   * @param version - 讀到的版本。The version read.
   * @param params - 新的輸入；省略時沿用原本的。New input.
   * @param duplicateDecision - 新的輸入在 Anki 已有同一張卡時的決定（同 `startDraft`）。省略時，原本的決定只在
   *   查到的還是同一張舊卡時沿用，換了一張就回 409 `DUPLICATE_FOUND`。The duplicate decision.
   * @returns 生成中的草稿。The generating draft.
   */
  retryDraft: (
    draftId: string,
    version: number,
    params?: Record<string, unknown>,
    duplicateDecision?: DuplicateDecision,
  ): Promise<ServerDraft> =>
    apiClient.post(`/drafts/${encodeURIComponent(draftId)}/retry`, {
      version,
      params,
      duplicate_decision: duplicateDecision ?? null,
    }),

  /**
   * 廢棄草稿（只限可建立、生成失敗的）。
   * Discards a ready or failed draft.
   * @param draftId - 草稿 ID。The draft.
   */
  discardDraft: (draftId: string): Promise<void> => apiClient.delete(`/drafts/${encodeURIComponent(draftId)}`),

  /**
   * 通用讀取：任何筆記類型，附上負責的 handler 與能不能改、刪。
   * Reads any note with its handler and permissions.
   * @param noteId - 筆記 ID。Note ID.
   * @returns 筆記、handler 與權限。The note.
   */
  getNote: (noteId: number): Promise<GenericNoteDetail> =>
    apiClient.get(`/notes/${noteId}`),

  /**
   * 透過 handler 讀取筆記（成組卡片的 handler 之後會附上整組）。
   * Reads a note through its handler.
   * @param handlerName - handler 名稱。Handler name.
   * @param noteId - 筆記 ID。Note ID.
   * @returns 筆記。The note.
   */
  readNote: (handlerName: string, noteId: number): Promise<NoteDetail> =>
    apiClient.get(`/handlers/${encodeURIComponent(handlerName)}/notes/${noteId}`),

  /**
   * 修改筆記欄位（只送有變的欄位）；回應是修改後的完整筆記與同步提醒。
   * Updates fields; only send the changed ones.
   * @param handlerName - handler 名稱（取自 `getNote` 的 `handler`）。Handler name.
   * @param noteId - 筆記 ID。Note ID.
   * @param fields - 欄位名 → 新值。Field name to new value.
   * @returns 修改後的筆記與同步提醒。The updated note.
   */
  updateNoteFields: (handlerName: string, noteId: number, fields: Record<string, string>): Promise<UpdateNoteResponse> =>
    apiClient.patch(`/handlers/${encodeURIComponent(handlerName)}/notes/${noteId}`, { fields }),

  /**
   * 整欄寫入一個 JSON 欄位：送出整個清單與讀取時的版本。別處改過時回 409（`JSON_FIELD_CONFLICT`），
   * 某一筆格式不對時回 422（`loc` 為 `["body", "items", 第幾筆, 鍵名]`）。
   * Writes a whole JSON field with the version read.
   * @param handlerName - handler 名稱。Handler name.
   * @param noteId - 筆記 ID。Note ID.
   * @param field - JSON 欄位。The field.
   * @param items - 整個清單。The whole list.
   * @param version - 讀取時拿到的版本。The version read.
   * @returns 寫入後的這一欄與同步提醒。The new state.
   */
  updateJsonField: (
    handlerName: string,
    noteId: number,
    field: string,
    items: Record<string, unknown>[],
    version: string,
  ): Promise<UpdateJsonResponse> =>
    apiClient.put(
      `/handlers/${encodeURIComponent(handlerName)}/notes/${noteId}/json/${encodeURIComponent(field)}`,
      { items, version },
    ),

  /**
   * 執行具名動作（`docs/wip/card_face_deep_links_web_FEAT_2026-11-29.md` D3）：`params` 不含 `action`。
   * 參數格式不對回 422（`detail` 的 `loc` 以 `body` 開頭）、要動的那一筆已經變了回 409（`JSON_ITEM_CHANGED`）、
   * 媒體參數不是對的上傳回 422（`MEDIA_FIELD_INVALID`）。回應是動作之後的完整筆記。
   * Runs a named action; the response is the note after the change.
   * @param handlerName - handler 名稱。Handler name.
   * @param noteId - 筆記 ID。Note ID.
   * @param action - 動作名稱（見 `action_schemas`）。The action.
   * @param params - 動作參數。The parameters.
   * @returns 動作之後的筆記與同步提醒。The note after the action.
   */
  runNoteAction: (
    handlerName: string,
    noteId: number,
    action: string,
    params: Record<string, unknown>,
  ): Promise<NoteActionResponse> =>
    apiClient.post(
      `/handlers/${encodeURIComponent(handlerName)}/notes/${noteId}/actions/${encodeURIComponent(action)}`,
      params,
    ),

  /**
   * 人脈卡的「AI 分析與話題」：同步呼叫 LLM（約半分鐘），只讀不寫。內文遮不遮名字看卡面開關 `text_unmasked`。
   * Asks the LLM to analyze a person and suggest topics (about half a minute).
   * @param noteId - 人脈卡的筆記 ID。The person's note ID.
   * @returns 分析與話題。The insight and topics.
   */
  suggestPersonTopics: (noteId: number): Promise<PersonTopicsResult> =>
    apiClient.post(`/handlers/person_profile/notes/${noteId}/topics`, undefined, { timeout: 100_000 }),

  /**
   * 口說卡的內建頭像（加音檔時選）。
   * Lists the built-in speaker avatars.
   * @returns 頭像清單。The avatars.
   */
  listAvatars: (): Promise<AvatarInfo[]> => apiClient.get('/avatars'),

  /**
   * 讀一個內建頭像的圖檔。
   * Reads one built-in avatar image.
   * @param filename - 頭像檔名。The avatar file name.
   * @returns 圖檔。The image.
   */
  getAvatar: (filename: string): Promise<Blob> =>
    apiClient.get(`/avatars/${encodeURIComponent(filename)}`, { responseType: 'blob' }),

  /**
   * 欄位搜尋：把「欄位按鈕＋關鍵字」的條件（條件之間是「且」）組成 Anki 查詢，交給卡片清單搜尋。
   * Builds an Anki query from field-search conditions (ANDed).
   * @param handlerName - handler 名稱。Handler name.
   * @param conditions - 條件。The conditions.
   * @returns 組好的 Anki 查詢。The Anki query.
   */
  buildSearchQuery: (handlerName: string, conditions: SearchCondition[]): Promise<{ query: string }> =>
    apiClient.post(`/handlers/${encodeURIComponent(handlerName)}/search-query`, { conditions }),

  /**
   * 刪除筆記與它的關聯。
   * Deletes a note and its relations.
   * @param handlerName - handler 名稱。Handler name.
   * @param noteId - 筆記 ID。Note ID.
   * @returns 同步提醒。The sync warning.
   */
  deleteNote: (handlerName: string, noteId: number): Promise<DeleteNoteResponse> =>
    apiClient.delete(`/handlers/${encodeURIComponent(handlerName)}/notes/${noteId}`),

  /**
   * 讀取 handler 的圖譜。
   * Reads a handler's graph.
   * @param handlerName - handler 名稱。Handler name.
   * @param options.deck - 牌組；省略或 `All Decks` 為全部牌組。The deck, or all.
   * @param options.noteType - 只看其中一種筆記類型。One of the handler's note types.
   * @param options.labelField - 節點名稱用的欄位；省略為 handler 的預設。The label field.
   * @param options.depth - 樹狀圖譜展開的層數（0＝全部）；其他圖譜不帶。Levels for tree graphs.
   * @returns 節點、連線與可選的名稱欄位。The graph.
   */
  getHandlerGraph: (
    handlerName: string,
    options: { deck?: string | null; noteType?: string | null; labelField?: string | null; depth?: number | null } = {},
  ): Promise<GraphData> =>
    apiClient.get(`/handlers/${encodeURIComponent(handlerName)}/graph`, {
      params: {
        deck: options.deck && options.deck !== 'All Decks' ? options.deck : undefined,
        note_type: options.noteType || undefined,
        label_field: options.labelField || undefined,
        depth: options.depth ?? undefined,
      },
    }),

  // ======================================================================
  // Relations (暫時保留原有路由)
  // ======================================================================

  /**
   * 取得知識圖譜 (Legacy: 直接透過 relations 端點)。
   * Fetches the knowledge graph (legacy: directly via the relations endpoint).
   * @deprecated Phase 9 後建議使用 getHandlerGraph。Prefer getHandlerGraph after Phase 9.
   * @param deckName - 可選的牌組篩選。Optional deck filter.
   * @returns 圖譜資料。Graph data.
   */
  getKnowledgeGraph: (deckName?: string): Promise<Pick<GraphData, 'nodes' | 'links'>> =>
    apiClient.get('/relations/graph', {
      params: deckName && deckName !== 'All Decks'
        ? { deck_name: deckName }
        : {},
    }),

  /**
   * 手動建立卡片關聯。
   * Manually creates a card relation.
   * @param relation - 關聯建立請求。Relation creation request.
   * @returns 建立結果。Creation result.
   */
  createRelation: (relation: CardRelationCreate) =>
    apiClient.post('/relations/', relation),

  /**
   * 刪除指定兩節點間的關聯。
   * Deletes the relation between two specified nodes.
   * @param relation - 來源/目標標籤與關聯類型。Source/target labels and relation type.
   * @returns 刪除筆數。Number of deleted relations.
   */
  deleteRelation: (
    relation: { source_label: string; target_label: string; relation_type: string }
  ): Promise<{ deleted_count: number }> =>
    apiClient.post('/relations/delete', relation),

  /**
   * 取得所有已註冊的關聯類型。
   * Fetches all registered relation types.
   * @returns 關聯類型名稱陣列。Array of relation type names.
   */
  getRelationTypes: (): Promise<string[]> =>
    apiClient.get('/relations/types'),

  /**
   * 同步清理孤兒關聯。後端拒絕時回 409：`RELATION_SYNC_EMPTY_ANKI`（不能強制）或
   * `RELATION_SYNC_NEEDS_FORCE`（確認後帶 force 重送）。
   * Syncs relations with Anki; pass `force` only after the user confirmed.
   */
  syncRelations: (force = false): Promise<RelationSyncResponse> =>
    apiClient.post('/relations/sync', null, { params: { force } }),

  // ======================================================================
  // 牌組
  // ======================================================================

  /**
   * 查詢所有牌組。
   * Lists all Anki decks.
   * @returns 牌組資訊陣列。Array of deck info objects.
   */
  listDecks: (): Promise<AnkiDeckInfo[]> =>
    apiClient.get('/decks'),

  /**
   * 新增牌組（`a::b::c` 會連上層一起建立），建好後後端同步 AnkiWeb 並等它完成。名稱不合格回 400、
   * 同名牌組已存在回 409；同步失敗時牌組仍已建立，回應帶 `sync_warning`。
   * Creates a deck (parents included) and syncs; 400 for an invalid name, 409 when it exists.
   * @param name - 牌組完整名稱。The full deck name.
   * @returns 新牌組在 Anki 裡的名稱與 ID。The created deck.
   */
  createDeck: (name: string): Promise<CreateDeckResponse> =>
    apiClient.post('/decks', { name }),

  /**
   * 讓 Anki 立即與 AnkiWeb 同步並等它完成（最久約 60 秒）；失敗時後端回 502（含同步衝突的說明）。
   * Syncs Anki with AnkiWeb now and waits for it; a failure is a 502.
   */
  syncAnki: (): Promise<void> =>
    apiClient.post('/anki/sync'),

  // ======================================================================
  // 卡片瀏覽 (Card Browse)：不經過 handler，任何筆記類型都能看
  // ======================================================================

  /**
   * 列出一頁卡片（新到舊）；牌組包含子牌組。
   * Lists one page of cards, newest first; a deck includes its sub-decks.
   * @param params.deck - 牌組完整名稱；省略為全部。Full deck name, or all decks.
   * @param params.q - 額外的 Anki 搜尋語句。Extra Anki search.
   * @param params.page - 頁碼（1 起算）。Page number.
   * @param params.pageSize - 每頁張數（上限 200）。Page size.
   * @param params.noteTypes - 只列這些筆記類型；空的或省略為不限。Only these note types.
   * @param params.depth - 包含幾層牌組（1＝牌組本身）；0 或省略為全部。Deck levels, 0 meaning all.
   * @returns 這一頁與總數。The page and the total.
   */
  browseCards: (params: {
    deck?: string
    q?: string
    page?: number
    pageSize?: number
    noteTypes?: string[]
    depth?: number
  }): Promise<CardPage> =>
    apiClient.get('/cards', {
      params: {
        deck: params.deck || undefined,
        q: params.q?.trim() || undefined,
        page: params.page,
        page_size: params.pageSize,
        note_type: params.noteTypes?.length ? params.noteTypes : undefined,
        depth: params.depth || undefined,
      },
      // 陣列送成 note_type=A&note_type=B（FastAPI 的寫法），不是預設的 note_type[]=A
      paramsSerializer: { indexes: null },
    }),

  /**
   * 讀取單一卡片與 Anki 渲染好的正反面。
   * Reads one card with its rendered faces.
   * @param cardId - Anki 卡片 ID。Card ID.
   * @returns 卡片與卡面 HTML。The card and its faces.
   */
  getCardView: (cardId: number): Promise<CardView> =>
    apiClient.get(`/cards/${cardId}`),

  /**
   * 讀取 Anki 媒體資料夾中的檔案（音檔、頭像）。
   * Reads a file from Anki's media folder.
   * @param filename - 單一檔名。A bare file name.
   * @returns 檔案內容（帶 MIME 類型；只有音訊、影片、圖片照實際類型，其他為 octet-stream）。
   *   The file as a Blob.
   */
  getAnkiMedia: (filename: string): Promise<Blob> =>
    apiClient.get(`/anki-media/${encodeURIComponent(filename)}`, { responseType: 'blob' }),

  /**
   * 讀回還沒用掉的上傳（暫存區裡的檔案，預覽用）。已經用掉、超過一天或後端重新部署過時回 404。
   * Reads back a staged upload.
   * @param filename - 上傳時回傳的檔名。The name returned by the upload.
   * @returns 檔案內容。The file as a Blob.
   */
  getStagedMedia: (filename: string): Promise<Blob> =>
    apiClient.get(`/media/${encodeURIComponent(filename)}`, { responseType: 'blob' }),

  /**
   * 「AI 語音」：卡片某個位置要念的文字與可選的角色（不合成）。
   * What a card position reads aloud and which voices can read it.
   * @param handlerName - handler 名稱。Handler name.
   * @param noteId - 筆記 ID。Note ID.
   * @param fieldName - 音檔要寫進的欄位，和卡面連結上的一樣。The audio field.
   * @param index - 連結上的位置。The slot from the link.
   * @returns 文字、語言與角色。The text, language and voices.
   */
  getTtsChoice: (handlerName: string, noteId: number, fieldName: string, index: string): Promise<TtsChoice> =>
    apiClient.get(`/handlers/${encodeURIComponent(handlerName)}/notes/${noteId}/tts`, {
      params: { field_name: fieldName, index },
    }),

  /**
   * 「AI 語音」：用一個角色合成，放進暫存區（不寫進 Anki）。逾時 700 秒：後端最多等
   * `TTS_ENGINES__VOICEPEAK__TIMEOUT`（預設 600）加上重試與退避約 18 秒，再加轉 mp3 最多 90 秒；nginx 的
   * `/api/` 是 720 秒。調高後端的 TIMEOUT 時這裡與 nginx 要一起調。
   * Synthesizes a card position into the staging area.
   * @param handlerName - handler 名稱。Handler name.
   * @param noteId - 筆記 ID。Note ID.
   * @param body - 欄位、位置、角色與念法（選填；沒給用預設的念法）。The field, slot, voice and optional style.
   * @returns 暫存檔與存檔要帶的說話者、頭像。The staged clip.
   */
  synthesizeTts: (
    handlerName: string,
    noteId: number,
    body: { field_name: string; index: string; voice: string; style?: VoicePeakStyle },
  ): Promise<TtsClip> =>
    apiClient.post(`/handlers/${encodeURIComponent(handlerName)}/notes/${noteId}/tts`, body, { timeout: 700_000 }),

  /**
   * 「AI 語音」的「✨ AI 推薦」：請 LLM 依卡片情境推薦這個角色逐句怎麼念（幾秒到半分鐘），不合成、不寫入。
   * Asks the LLM how a voice should read a card position, sentence by sentence.
   * @param handlerName - handler 名稱。Handler name.
   * @param noteId - 筆記 ID。Note ID.
   * @param body - 欄位、位置與角色。The field, slot and voice.
   * @returns 念法與理由。The style and the reason.
   */
  recommendTtsStyle: (
    handlerName: string,
    noteId: number,
    body: { field_name: string; index: string; voice: string },
  ): Promise<TtsStyleRecommendation> =>
    apiClient.post(`/handlers/${encodeURIComponent(handlerName)}/notes/${noteId}/tts/style`, body, { timeout: 100_000 }),

  /**
   * 上傳一個檔案（`docs/wip/media_upload_FEAT_2026-10-20.md` D1、D2）：只放在後端的暫存區，不寫進 Anki。
   * 回傳的檔名填進建卡或修改欄位的媒體欄位，那個請求成功時才存進 Anki。格式不符回 415
   * （`MEDIA_TYPE_UNSUPPORTED`）、太大回 413（`MEDIA_TOO_LARGE`）、轉檔失敗回 422（`MEDIA_CONVERT_FAILED`）、
   * 後端沒有 ffmpeg 回 503（`MEDIA_CONVERTER_UNAVAILABLE`）。
   * Uploads (stages) one file; the backend names it.
   * @param file - 檔案（或錄音的 Blob）。The file.
   * @param kind - 種類。The kind.
   * @param options.fileName - 表單裡的檔名；省略時 File 用自己的名字、Blob 用 `upload`（後端不採用）。A form file name.
   * @param options.onProgress - 上傳進度 0–1；瀏覽器算不出總量時為 null。Upload progress, or null.
   * @param options.signal - 取消上傳。Aborts the upload.
   * @returns 檔名、種類與大小（轉檔的是轉檔後的大小）。The staged name, kind and size.
   */
  uploadMedia: (
    file: Blob,
    kind: MediaKind,
    options: { fileName?: string; onProgress?: (fraction: number | null) => void; signal?: AbortSignal } = {},
  ): Promise<MediaUploadResponse> => {
    const form = new FormData();
    form.append('kind', kind);
    form.append('file', file, options.fileName ?? (file instanceof File ? file.name : 'upload'));
    return apiClient.post('/media', form, {
      // 蓋掉實例預設的 application/json：axios 看到 FormData 配 JSON 類型會把表單轉成 JSON 字串
      headers: { 'Content-Type': 'multipart/form-data' },
      signal: options.signal,
      onUploadProgress: (event) => options.onProgress?.(event.total ? event.loaded / event.total : null),
    });
  },

  // ======================================================================
  // 能力路由 (Capability Routes)
  // ======================================================================

  /**
   * 列出全部用途鍵各能力的生效設定，以及各能力可選的 provider 與模型。
   * Lists every route key's per-capability state plus the selectable providers.
   * @returns 用途清單、可選項目與 DB 是否可讀。Routes, providers, and DB availability.
   */
  listCapabilityRoutes: (): Promise<CapabilityRoutesResponse> =>
    apiClient.get('/capability-routes'),

  /**
   * 為一個用途（或全域 `*`）在一種能力上設定 provider、模型與 effort。
   * Stores the provider / model / effort of a route key (or `*`) for one capability.
   * @param routeKey - 用途鍵。Route key.
   * @param capability - 能力，例如 `llm`。Capability, e.g. `llm`.
   * @param choice - 選擇；模型不使用 effort 時 effort 為 null。The choice.
   * @returns 寫入後這個用途鍵的狀態。The key's state after the write.
   */
  putCapabilityRoute: (routeKey: string, capability: string, choice: RouteUpdate): Promise<CapabilityRoute> =>
    apiClient.put(`/capability-routes/${encodeRouteKey(routeKey)}/${encodeURIComponent(capability)}`, choice),

  /**
   * 恢復一個用途在一種能力上的預設（刪除該列；孤兒鍵也可刪除）。
   * Restores a route key's default for one capability (orphan keys included).
   * @param routeKey - 用途鍵。Route key.
   * @param capability - 能力。Capability.
   * @returns 刪除結果與之後的狀態。The delete result and the state afterwards.
   */
  deleteCapabilityRoute: (routeKey: string, capability: string): Promise<RouteDeleteResponse> =>
    apiClient.delete(`/capability-routes/${encodeRouteKey(routeKey)}/${encodeURIComponent(capability)}`),

  /**
   * 打開或關掉全域（`*` 文字、`*voice` 語音）的「全局生效」開關。
   * Turns a global's "global switch" on or off.
   * @param globalKey - 全域鍵。The global key.
   * @param enabled - true 為打開。true to turn it on.
   * @returns 改完之後該全域的狀態。The global's state afterwards.
   */
  putGlobalSwitch: (globalKey: string, enabled: boolean): Promise<CapabilityRoute> =>
    apiClient.put(`/capability-routes/${encodeRouteKey(globalKey)}/switch`, { enabled }),

  // ======================================================================
  // Dashboard
  // ======================================================================

  /**
   * 讀取儀表板（後端快取 60 秒；有任何區塊或服務失敗時不快取，建卡草稿每次重新讀）。
   * Reads the dashboard; the backend caches it for 60 seconds unless something failed, and always reads the draft again.
   * @param refresh - true 時略過快取重新查 Anki。true bypasses the cache.
   * @returns 儀表板。The dashboard.
   */
  getDashboard: (refresh = false): Promise<DashboardResponse> =>
    apiClient.get('/dashboard', { params: refresh ? { refresh: true } : undefined }),

  /**
   * 馬上和 AnkiWeb 同步（重新整理按鈕用；不受防抖限制，最長約 60 秒）。同步失敗也正常回應，原因在 `kind`。
   * Syncs with AnkiWeb right away for the refresh button; a failed sync still answers, with its `kind`.
   * @returns 這次同步的結果。The outcome of this sync.
   */
  syncDashboard: (): Promise<DashboardSyncStatus | null> => apiClient.post('/dashboard/sync'),

  // ======================================================================
  // Health
  // ======================================================================

  /**
   * 檢查後端健康狀態。
   * Checks the backend health status.
   * @returns 健康狀態物件。Health status object.
   */
  checkHealth: (): Promise<{ status: string }> =>
    axios.get('/api/health').then((res) => res.data),
};
