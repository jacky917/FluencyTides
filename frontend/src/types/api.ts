/**
 * FluencyTides API 型別定義。
 * FluencyTides API type definitions.
 *
 * 與後端的 Pydantic 模型對齊；handler 與筆記的部分見 `backend/app/schemas/notes.py`
 * （handlers 計畫書 §4）。
 * Mirrors the backend Pydantic models.
 */

/**
 * 後端呼叫其他服務（Anki、LLM、語音轉文字…）失敗的類型；所有服務共用同樣的八種。
 * 和後端的 `FailureKind`（`backend/app/core/exceptions/failure_kind.py`）一一對應，後端有測試核對兩邊。
 * Why a backend call to another service failed; the same eight kinds for every service. Mirrors the backend's
 * `FailureKind`, and a backend test checks the two lists against each other.
 */
export type FailureKind =
  | 'unreachable'
  | 'timeout'
  | 'outcome_unknown'
  | 'rate_limited'
  | 'quota'
  | 'config'
  | 'rejected'
  | 'upstream';

// ============================================================================
// Handler 與能力（GET /handlers）
// ============================================================================

/** 建卡管道。Where a card can be created from. */
export type CreateChannel = 'web' | 'tg' | 'script';

/** 一項操作是否開放；不開放時 `reason` 必有值。Whether an operation is offered. */
export interface Operation {
  supported: boolean;
  reason: string | null;
}

/** 建卡能力（計畫書 D2）。The create capability. */
export interface CreateCapability extends Operation {
  /** 含 web 可選；非空但不含 web 反灰並顯示 reason；空陣列不顯示。 */
  channels: CreateChannel[];
  flow: 'form' | 'preview' | null;
  deck: 'selected' | 'fixed' | null;
  fixed_deck: string | null;
  /** 建卡建出的筆記類型。The note type created. */
  note_type: string | null;
}

/** 圖譜能力；`links` 表示有關聯連線。The graph capability. */
export interface GraphCapability extends Operation {
  links: boolean;
  /**
   * 排版：`force` 力導向網路；`tree` 卡片＋同名子牌組的主題樹（可設層數，三語對話卡）。舊後端沒有這個鍵，視為 `force`。
   * How the graph is laid out; missing on older backends, meaning `force`.
   */
  layout?: 'force' | 'tree';
}

/** 一個 handler 的全部能力。All capabilities of a handler. */
export interface HandlerCapabilities {
  create: CreateCapability;
  read: Operation;
  update_fields: Operation;
  /** 網頁以表單編輯 JSON 欄位（格式見 `json_field_specs`）。Editing JSON fields as forms. */
  update_json?: Operation;
  delete: Operation;
  actions: string[];
  graph: GraphCapability;
  /** 卡片頁的欄位搜尋（欄位按鈕見 `search_fields`）。Field search on the card page. */
  search?: Operation;
  /**
   * 網頁的「AI 整理」：一段描述經 LLM 整理成建議，編輯、勾選後寫入（`docs/wip/person_llm_fill_FEAT_2026-11-23.md`）。
   * The web "AI 整理": a description organized into proposals, edited and ticked before writing.
   */
  fill?: Operation;
}

/** 欄位搜尋的一個欄位按鈕。One field-search button. */
export interface SearchField {
  /** API 用的鍵；`*` 保留給「全部欄位」。The API key. */
  key: string;
  /** 按鈕上的名稱。The label. */
  title: string;
}

/** 欄位搜尋的一個條件。One field-search condition. */
export interface SearchCondition {
  /** 欄位按鈕的鍵；`*` 表示任何欄位。The button key, or `*`. */
  field: string;
  /** 關鍵字（部分符合）。The keyword. */
  value: string;
}

/** `GET /handlers` 的一項。One handler. */
export interface HandlerInfo {
  name: string;
  /** 中文名稱。Display title. */
  title: string;
  /** 負責的筆記類型。The note types it owns. */
  note_types: string[];
  capabilities: HandlerCapabilities;
  /** 網頁建卡表單的 JSON Schema；沒有表單時為 null。The create form schema, or null. */
  create_schema: Record<string, unknown> | null;
  /**
   * 網頁預覽流程的草稿表單（JSON Schema），送到 `POST /handlers/{name}/draft`；沒有這個流程時為 null。
   * The draft form schema of the web preview flow, or null.
   */
  draft_schema?: Record<string, unknown> | null;
  /** JSON 欄位：不能直接修改，網頁唯讀顯示。JSON fields, read-only. */
  json_fields: string[];
  /** 能以表單編輯的 JSON 欄位：標題與每一筆的 JSON Schema。Editable JSON fields. */
  json_field_specs?: Record<string, JsonFieldSpec>;
  /**
   * 網頁能呼叫的具名動作 → 參數的 JSON Schema（不含 `action`；只給 TG 的動作不列）。網頁從這裡讀選項，
   * 例如 `delete_entry` 能刪哪些欄位（`properties.field_name.enum`）。
   * The named actions the web may call and their parameter schemas.
   */
  action_schemas?: Record<string, Record<string, unknown>>;
  /** 卡面各區塊的「+」（深連結 `psec`）對應的欄位，鍵是模板用的區塊代號。The fields behind each section's "+". */
  card_sections?: Record<string, string[]>;
  /**
   * 媒體欄位 → 種類：欄位彈窗顯示上傳元件，修改時只能填 `POST /media` 命名格式的檔名、原值或空白。
   * 建卡表單不看這裡，看 `create_schema` 的 `x-ui`（只有標準建立會自動標上）。
   * Media fields and their kinds, used by the field modal; the create form reads `x-ui` instead.
   */
  media_fields: Record<string, 'audio' | 'image'>;
  /** 欄位搜尋的欄位按鈕；不開放時為空。The field-search buttons. */
  search_fields?: SearchField[];
}

// ============================================================================
// 筆記（/notes、/handlers/{name}/notes）
// ============================================================================

/** 一個欄位（依筆記類型的順序）。A field, in note-type order. */
export interface NoteField {
  name: string;
  value: string;
}

/** 單一筆記（handler 讀取的回應）。A single note. */
export interface NoteDetail {
  note_id: number;
  note_type: string;
  tags: string[];
  cards: number[];
  fields: NoteField[];
}

/** 能不能做某件事；不允許時 `reason` 必有值。Whether an action is allowed. */
export interface Permission {
  allowed: boolean;
  reason: string | null;
}

/** 對這張筆記能做的事。What may be done to a note. */
export interface NotePermissions {
  update_fields: Permission;
  /** 以表單編輯 JSON 欄位。Editing JSON fields as forms. */
  update_json?: Permission;
  delete: Permission;
}

/** 一個能以表單編輯的 JSON 欄位。An editable JSON field. */
export interface JsonFieldSpec {
  title: string;
  /** 每一筆的 JSON Schema。The JSON Schema of one item. */
  item_schema: Record<string, unknown>;
  /**
   * 怎麼調順序：`manual` 是編輯器的上移、下移（和整欄一起儲存）；`segmented` 是卡面分段顯示，一筆只能在自己那一段裡
   * 移動，每移一次呼叫 `move_item`（排序模式）；`fixed` 是卡面自己排（例如依時間），不能手動調。舊的後端沒有這個鍵時當成 `manual`。
   * How the order is changed; missing means `manual`.
   */
  reorder?: 'manual' | 'segmented' | 'fixed';
  /** 段名，依卡面的順序；不是 `segmented` 時為空。The segment names in card-face order. */
  segments?: string[];
  /** 記那一筆時間的鍵（「改時間」用）；沒有時為空。The keys holding the item's time. */
  time_keys?: string[];
}

/** 一個 JSON 欄位目前的內容。A JSON field's current content. */
export interface JsonFieldState {
  /** 解析好的清單；欄位壞掉時為空。The items; empty when the field is corrupted. */
  items: unknown[];
  /**
   * 每一筆的指紋（和 `items` 一一對應，算法和人脈卡的卡面模板相同）；可能重複，要和序號一起用。
   * 所有 JSON 欄位都有，但算的是人脈卡的鍵：其他卡片（口說卡）的指紋分不出哪一筆，不能拿來找同一筆。
   * Each item's fingerprint, as the person card template computes it; meaningless on other cards.
   */
  fingerprints: string[];
  /** 欄位原始字串的雜湊；寫入時送回，用來偵測別處的修改。The version to send back. */
  version: string;
  /** 欄位壞掉時的原因（這時不能編輯）。Why the field is unreadable. */
  error: string | null;
  /**
   * 每一筆在卡面上屬於哪一段（和 `items` 一一對應，段名見 `JsonFieldSpec.segments`；不屬於任何一段的為 null）。
   * 不分段的清單、欄位壞掉時為 null 或沒有。Each item's card-face segment.
   */
  segments?: (string | null)[] | null;
}

/** `PUT .../json/{field}` 的回應。The JSON field write result. */
export interface UpdateJsonResponse extends JsonFieldState {
  sync_warning: string | null;
}

/** `GET /notes/{note_id}`：附上負責的 handler 與權限。The generic read. */
export interface GenericNoteDetail extends NoteDetail {
  /** 負責的 handler；沒有 handler 負責這種筆記類型時為 null。The owning handler, or null. */
  handler: string | null;
  permissions: NotePermissions;
  /** JSON 欄位目前的內容；能以表單編輯的看 handler 的 `json_field_specs`。The JSON fields' content. */
  json_fields?: Record<string, JsonFieldState>;
  /** 卡面開關（有欄位的開關每個欄位一筆）。The card-face switches. */
  toggles?: CardToggleState[];
}

/** 一個卡面開關與目前是開是關；以 `set_toggle` 動作切換。A card-face switch. */
export interface CardToggleState {
  /** 開關的鍵，例如 `text_unmasked`、`hidden`。The switch key. */
  name: string;
  title: string;
  /** 針對哪個欄位；整張筆記一個開關時為 null。The field, or null. */
  field: string | null;
  on: boolean;
}

/** 具名動作的回應：動作之後的完整筆記與同步提醒。The note after a named action. */
export interface NoteActionResponse extends GenericNoteDetail {
  sync_warning: string | null;
}

/** 口說卡的一個內建頭像（`GET /avatars`）。A built-in speaker avatar. */
export interface AvatarInfo {
  /** 加音檔時填進 `avatar`；圖檔用 `GET /avatars/{filename}`。The file name. */
  filename: string;
  /** 預設的說話者名稱。The default speaker. */
  speaker: string;
}

/** 「AI 語音」可以選的一個角色。A voice the AI voice dialog can choose. */
export interface TtsVoice {
  /** 完整的角色 ID（`<引擎 ID>:<角色 ID>`），生成時填進 `voice`。The full voice ID. */
  id: string;
  /** 角色名；存進卡片時當說話者。The voice's name. */
  name: string;
  /** 以角色名命名的內建頭像；沒有時是空字串。The voice's built-in avatar, or empty. */
  avatar: string;
  /** 是否標星號（常用角色，排在右邊）。Whether the voice is starred (shown on the right). */
  starred: boolean;
  /** 可以調的念法；不支援念法時是 null。The reading-style controls, or null. */
  style: TtsStyleControls | null;
}

/** 一個角色的念法控制項：`kind` 決定用哪個編輯元件。A voice's reading-style controls; `kind` picks the editor. */
export interface TtsStyleControls {
  kind: string;
  /** 引擎自訂；`voicepeak` 是 {@link VoicePeakControls}。Engine-specific. */
  controls: Record<string, unknown>;
}

/** 一條可以調的數值（情緒強度或參數）的範圍。The range of one adjustable value. */
export interface StyleRange {
  min: number;
  max: number;
  default: number;
  step: number;
}

/** VOICEPEAK 一個角色的念法控制項（名稱是日文原文）。A VOICEPEAK voice's controls. */
export interface VoicePeakControls {
  emotions: { id: string; label: string }[];
  emotion_range: StyleRange;
  /**
   * speed、pitch、pause、volume，依序。min、max、default、step 是引擎原本的數值（給 LLM 的提示詞）；
   * 念法裡的參數值與滑桿用 `display` 的刻度（-100～+100、0 是預設，由後端換算）。
   * The four parameters, in order; style values and sliders use the `display` scale.
   */
  parameters: (StyleRange & { id: string; label: string; display: StyleRange })[];
}

/** VOICEPEAK 一句的念法：情緒強度與四個參數（-100～+100 的顯示刻度，省略＝預設）。One sentence's VOICEPEAK reading. */
export interface VoicePeakSegment {
  emotions: Record<string, number>;
  speed?: number;
  pitch?: number;
  pause?: number;
  volume?: number;
}

/** VOICEPEAK 的念法：每句一段，和 `TtsChoice.sentences` 一一對應。A VOICEPEAK reading style. */
export interface VoicePeakStyle {
  kind: 'voicepeak';
  segments: VoicePeakSegment[];
}

/** `POST …/notes/{id}/tts/style`：AI 推薦的念法與理由。The recommended style and the reason. */
export interface TtsStyleRecommendation {
  style: { kind: string } & Record<string, unknown>;
  reason: string;
}

/** `GET …/notes/{id}/tts`：這個位置要念什麼、哪些角色能念。What a card position reads and who can read it. */
export interface TtsChoice {
  text: string;
  /** 切好的句子；念法的 segments 與它一一對應。The sentences, matching the style's segments. */
  sentences: string[];
  language: 'ZH' | 'JA' | 'EN';
  /** 依顯示順序：沒標星號的在前（左）、標星號的在後（右）；不會是空的。In display order; never empty. */
  voices: [TtsVoice, ...TtsVoice[]];
  default_voice: string;
}

/** `POST …/notes/{id}/tts`：生成好、在暫存區等著的音檔。A synthesized clip in the staging area. */
export interface TtsClip {
  /** 暫存區的檔名（mp3）；存檔時填進 `audio`。The staged file name. */
  filename: string;
  kind: 'audio';
  size: number;
  /** 存檔時填進 `speaker`。The speaker to save. */
  speaker: string;
  /** 存檔時填進 `avatar`；沒有時是空字串。The avatar to save, or empty. */
  avatar: string;
}

/** 人脈卡「AI 分析與話題」的分析。The insight into a person. */
export interface PersonInsight {
  portrait: string;
  values: string;
  communication: string;
  current_state: string;
  cautions: string;
}

/** 一個話題。One topic. */
export interface TopicSuggestion {
  title: string;
  why: string;
  opener: string;
}

/** `POST /handlers/person_profile/notes/{id}/topics` 的回應（名字已換回）。The topics result. */
export interface PersonTopicsResult {
  insight: PersonInsight;
  topics: TopicSuggestion[];
}

/** `POST /handlers/{name}/notes` 的請求。The create request. */
export interface CreateNoteRequest {
  /** 牌組；handler 的建卡牌組固定時忽略，不存在時後端自動建立。The deck. */
  deck: string;
  /** 必須是該 handler 的 `create.note_type`。Must be the handler's create note type. */
  note_type: string;
  /** 標準建立是 `{欄位名: 值}`；其他 handler 依 `create_schema`。The parameters. */
  params: Record<string, unknown>;
  /** 使用者加的標籤（不能有空白、不能是系統標籤）；建卡後另外加上。User tags. */
  tags?: string[];
  /**
   * 從預覽流程的草稿建立時帶上（ID 與讀到的版本成對）；成功後後端清空草稿，版本不符時回 409。
   * The draft being created and the version read.
   */
  draft?: { id: string; version: number };
}

/** 這種卡片用過的一個標籤與次數。A tag and how many notes use it. */
export interface TagCount {
  tag: string;
  count: number;
}

/** 草稿建議的標籤。A tag suggested with a draft. */
export interface SuggestedTag {
  tag: string;
  /** 這種卡片是否用過；false 表示建卡時會新增一個標籤。Whether it already exists. */
  existing: boolean;
}

/** 草稿的生成結果：預先填好的建立參數。The generated create parameters. */
export interface DraftResult {
  params: Record<string, unknown>;
  /** LLM 建議的標籤（建卡時放進請求的 `tags`）。Suggested tags. */
  suggested_tags: SuggestedTag[];
}

/**
 * 草稿的狀態：生成中、可建立、生成失敗、從草稿建立中，以及填表建卡暫時佔用（沒有輸入與生成結果）。
 * Draft status; `form_creating` is a form create holding the slot.
 */
export type DraftStatus = 'generating' | 'ready' | 'failed' | 'creating' | 'form_creating';

/**
 * 後端的建卡草稿：全站同一時間最多一份（`docs/wip/server_drafts_FEAT_2026-11-04.md` §4.1）。
 * The backend create draft; at most one site-wide.
 */
export interface ServerDraft {
  id: string;
  /** handler 名稱。The handler. */
  handler: string;
  status: DraftStatus;
  /** 生成的輸入；填表建卡佔用時為 null。The generation input. */
  input: Record<string, unknown> | null;
  /** 生成結果，只有 ready、creating 時有值（form_creating 沒有）。The result. */
  result: DraftResult | null;
  /** 網頁的編輯狀態，第一次存檔前為 null。The web editing state. */
  state: Record<string, unknown> | null;
  /**
   * 只有 failed 時有值；欄位和 ErrorResponse 的同名欄位相同。
   * Why the generation failed; the same fields as ErrorResponse.
   */
  error: Pick<ErrorResponse, 'error_code' | 'message' | 'kind' | 'retryable'> | null;
  /** 每次轉換加一；修改、重試、建立時帶上。Bumped on every change. */
  version: number;
  created_at: string;
  updated_at: string;
  generation_started_at: string | null;
}

/**
 * 「AI 整理」的一項建議（`person_profile_ingest.Proposal`）：種類與內容。
 * One "AI 整理" proposal: its kind and data.
 */
export type FillProposalKind =
  | 'display_name'
  | 'interaction'
  | 'followup'
  | 'goal'
  | 'family'
  | 'field'
  | 'history_add'
  | 'history_end'
  // 使用者修改卡片原本的內容（不是 LLM 的建議）
  | 'edit_field'
  | 'edit_item';

/** 「AI 整理」的一項建議。One "AI 整理" proposal. */
export interface FillProposal {
  kind: FillProposalKind;
  data: Record<string, unknown>;
}

/**
 * 「AI 整理」草稿的生成結果（`result.params`）：模式、要補的卡、建新卡的牌組、建議，與寫到一半時的進度。
 * The generated "AI 整理" result, with the progress of a partial write.
 */
/**
 * 卡片原本的一筆（`person_profile_ingest.known_items`）：修改時以 `edit_item` 寫回。
 * One original entry of a list, edited back with `edit_item`.
 */
export interface FillKnownItem {
  /** 在清單裡的序號。The index in the list. */
  index: number;
  /** 寫入時找回同一筆用。Finds the same entry when writing. */
  fingerprint: string;
  /** 能改的值（剛好是那個清單能改的鍵；沒有的為 null）。The editable values. */
  values: Record<string, unknown>;
  text: string;
  /** 還有效（會變的資料裡劃掉的為 false）。Whether it is still active. */
  active: boolean;
}

/**
 * 卡片上已經有的資料（`person_profile_ingest.known_summary`），和提示裡給 LLM 的相同。
 * What the card already has, the same as the LLM was told.
 */
export interface FillKnown {
  /** 文字欄位：欄位名 → 內容。Text fields. */
  fields: Record<string, string>;
  /** 會變的欄位：有效的與劃掉的。Changing fields, active and struck out. */
  lists: Record<string, { current: string[]; past: string[] }>;
  /** 還沒完成的待追蹤。Open follow-ups. */
  followups: string[];
  goals: string[];
  family: string[];
  /** 最近的互動（「日期：聊了什麼」）。Recent interactions. */
  interactions: string[];
  /** 各清單原本的項目（可以修改）。The original entries of each list. */
  items?: Record<string, FillKnownItem[]>;
}

export interface FillResultParams {
  mode: 'update' | 'create';
  /** 要補的卡；建新卡時建好後才有。The card, set once a new card is created. */
  note_id: number | null;
  deck: string | null;
  proposals: FillProposal[];
  /** 卡片上已經有的資料；建新卡時為 null。What the card already has, or null for a new card. */
  known: FillKnown | null;
  /**
   * 清單項目各鍵的名稱（`person_profile_ingest.item_labels`）。鍵的集合就是輸入框的集合、順序就是輸入框的順序：
   * 不能只為了顯示名稱加鍵。舊的草稿沒有，`fillParams` 補成空物件（`keyLabel` 再退回後備名稱）；文字欄位也沒有。
   * The names of list item keys; the keys are also the inputs and their order. Old drafts get `{}`.
   */
  labels: Partial<Record<string, Record<string, string>>>;
  /** 已寫入的建議序號。The indexes already written. */
  saved: number[];
  /** 上次沒寫入的建議與原因（鍵是序號字串）。Why some were not written. */
  errors: Record<string, string>;
}

/** `POST /drafts/{id}/apply` 的回應。The result of writing an "AI 整理" draft. */
export interface ApplyFillResponse {
  /** 勾選的都寫入了（草稿已結束）。Whether everything ticked was written. */
  done: boolean;
  note_id: number | null;
  saved: number[];
  /** 沒寫入的建議與原因（鍵是序號字串）。Why some were not written. */
  errors: Record<string, string>;
  sync_warning: string | null;
  /** 還沒寫完時的草稿。The draft when it stays. */
  draft: ServerDraft | null;
}

/** 三語對話卡的一句參考答案（草稿與建卡參數）。One trilingual reference answer. */
export interface TrilingualReference {
  content: string;
  /** 說明：對象與場合、語氣的關鍵或場景補充。The note. */
  note: string;
  /** 熟識度 0–9；null 表示未標。Familiarity, or null. */
  familiarity: number | null;
}

/** 三語對話卡的建立參數（草稿就是這個形狀）。Trilingual create parameters. */
export interface TrilingualCreateParams {
  /** 短標題，也是子牌組名（後端 `trilingual_title.py`）。The short title, also the child deck name. */
  title: string;
  prompt: string;
  context: string;
  references_zh: TrilingualReference[];
  references_ja: TrilingualReference[];
  references_en: TrilingualReference[];
}

/**
 * 生成前發現 Anki 已有同一張卡時的決定：`overwrite` 新卡建好後刪掉舊卡、`allow` 允許重複。
 * The decision on a duplicate found before generating.
 */
export type DuplicateDecision = 'overwrite' | 'allow';

/** 409 `DUPLICATE_FOUND` 附上的舊卡（外語糾錯：同一句原文的母卡，純文字）。The existing card. */
export interface DuplicateCard {
  note_id: number;
  original_text?: string;
  correct_answer?: string;
  reorganized_expression?: string;
}

/** 外語糾錯 LLM 萃取的一個知識點（子卡）。One micro point (a micro card). */
export interface ExpressionMicroPoint {
  original_phrase: string;
  target_phrase: string;
  native_translation: string;
  context_hint: string;
  context_sentence: string;
  error_hint: string;
}

/** 外語糾錯的 LLM 結果。The expression correction LLM result. */
export interface ExpressionCorrectionResult {
  /** 原文，錯的片段以 `<u>…</u>` 標出。The original with errors marked by `<u>`. */
  error_comparison: string;
  grammar_correction: string;
  reorganized_expression: string;
  grammar_micro_points: ExpressionMicroPoint[];
  reorganized_micro_points: ExpressionMicroPoint[];
}

/** 外語糾錯的建立參數（草稿就是這個形狀）。Expression correction create parameters. */
export interface ExpressionCreateParams {
  original_text: string;
  context: string;
  source_tag: string;
  native_language: string;
  target_language: string;
  user_grammar_correction: string;
  user_reorganization: string;
  llm_result: ExpressionCorrectionResult;
  /** 要建立的子卡編號（1 起算，文法修正在前）；null 表示全部。Micro cards to create. */
  selected_indices: number[] | null;
  allow_duplicate: boolean;
  /** 覆蓋：新卡建好後刪掉的舊母卡。The old master to replace. */
  replace_note_id: number | null;
}

/** 建卡結果。The created notes. */
export interface CreateNoteResponse {
  note_ids: number[];
  /** 實際建立的牌組。The deck actually used. */
  deck: string;
  /**
   * 建立後要注意的事（加標籤失敗、建立後的後續處理例如刪舊卡失敗、同步 AnkiWeb 失敗），以換行分隔；
   * 卡片仍已建立。Warnings after creating, if any.
   */
  sync_warning: string | null;
}

/** `PATCH` 的回應：修改後的完整筆記與同步提醒。The updated note and sync warning. */
export interface UpdateNoteResponse extends NoteDetail {
  sync_warning: string | null;
}

/** `DELETE` 的回應。The delete result. */
export interface DeleteNoteResponse {
  sync_warning: string | null;
}

// ============================================================================
// 牌組（GET /decks、POST /decks）
// ============================================================================

/** Anki 牌組基本資訊。Basic Anki deck information. */
export interface AnkiDeckInfo {
  deck_name: string;
  deck_id: number;
}

/** `POST /decks` 的回應（deck_create 計畫書 §5.3）。The create-deck response. */
export interface CreateDeckResponse {
  /** Anki 裡實際的牌組名稱（後端整理過空白），用它選取新牌組。The name as stored in Anki. */
  deck_name: string;
  deck_id: number;
  /** 同步 AnkiWeb 失敗時的提醒；牌組仍已建立。A warning when the sync failed. */
  sync_warning: string | null;
}

/** `POST /media` 的回應（media_upload 計畫書 D2）。The upload response. */
export interface MediaUploadResponse {
  /** 後端產生的檔名：填進媒體欄位，建卡或修改成功時才以這個名字存進 Anki。The staged file name. */
  filename: string;
  kind: 'audio' | 'image';
  /** 檔案大小（位元組）；轉檔過的是轉檔後的大小。The size in bytes. */
  size: number;
}

// ============================================================================
// 統一錯誤回應
// ============================================================================

/** 後端統一錯誤回應結構。Unified backend error response structure. */
export interface ErrorResponse {
  error_code: string;
  message: string;
  /** 後端呼叫的服務失敗時的失敗類型；不是這類失敗時為 null。The failure kind, when a service the backend calls failed. */
  kind?: FailureKind | null;
  /**
   * 後端呼叫的那個服務，同樣的請求稍後再送有沒有機會成功；不知道時為 null。只有 false 可以依賴（再試也沒用）。
   * Whether the same request to that service can succeed later; only `false` is a signal to rely on.
   */
  retryable?: boolean | null;
  details?: unknown;
  /** HTTP 狀態碼（由 API client 的攔截器補上）。HTTP status, added by the API client interceptor. */
  status?: number;
}

// ============================================================================
// 關聯同步 (Relation Sync)
// ============================================================================

/** `POST /relations/sync` 的回應。Response of the relation sync. */
export interface RelationSyncResponse {
  deleted_count: number;
  scanned_notes: number;
  orphan_notes: number;
  /** false＝清理前與 AnkiWeb 同步失敗，以本機收藏為準。False when the AnkiWeb sync before cleanup failed. */
  ankiweb_synced: boolean;
}

// ============================================================================
// 能力路由 (Capability Routes)
// ============================================================================

/**
 * 生效的層：用途自己的設定、它的全域（文字 `*` 或語音 `*voice`，見 `global_key`）、`.env` 預設。
 * The winning layer: the key itself, its global (see `global_key`), or `.env`.
 */
export type RouteSource = 'route' | 'global' | 'env';

/** 一組選擇。A choice of provider / model / effort. */
export interface RouteChoice {
  /**
   * 由誰提供：`llm` / `audio_llm` 為端點 ID、`stt` 為 `whisper`、`audio_eval` 為策略名。
   * Who provides it: an endpoint ID, `whisper`, or a strategy name.
   */
  provider: string;
  /** 模型名；不需要模型的能力為 null。Model name, or null. */
  model: string | null;
  effort: string | null;
}

/** 寫入用的選擇（`PUT /capability-routes/{key}/{capability}`）。A choice to store. */
export interface RouteUpdate {
  provider: string;
  /** 模型名；策略（`audio_eval`）為 null。Model name; null for strategies. */
  model: string | null;
  effort: string | null;
}

/** 解析時被跳過的一層與原因。A skipped layer and why. */
export interface RejectedLayer {
  route_key: string;
  reason: string;
}

/** 一個用途鍵在一種能力上的狀態。The state of one key for one capability. */
export interface CapabilityState {
  source: RouteSource;
  effective: RouteChoice;
  /** 生效設定的顯示標籤（`llm` 為寫進卡片的模型標籤）。The display label. */
  label: string;
  stored: RouteChoice | null;
  rejected: RejectedLayer[];
  db_unavailable: boolean;
  /** 生效設定目前無法使用的原因。Why the effective setting is unusable right now. */
  problem: string | null;
  /** 這個鍵是否宣告了這個能力；false＝孤兒設定，只能刪除。false rows can only be deleted. */
  declared: boolean;
  /** 這個能力所屬的全域：`*`（文字）或 `*voice`（語音）。The global this capability falls back to. */
  global_key: string;
  /** 全域的全局生效開著，這個鍵自己的設定目前不生效。The global switch overrides this key. */
  forced: boolean;
}

/** 一個用途鍵與它各能力的狀態（`*`、`*voice` 為文字與語音全域）。One route key and its capabilities. */
export interface CapabilityRoute {
  route_key: string;
  description: string | null;
  /** false＝DB 中的孤兒鍵，只能刪除。false for orphan rows, which can only be deleted. */
  declared: boolean;
  /** 能力 → 狀態。Capability to state. */
  capabilities: Record<string, CapabilityState>;
  /**
   * 全域的「全局生效」開關是否開著；不是全域鍵、或讀不到設定（不知道）時為 null。
   * The global switch; null for other keys, or while the settings cannot be read.
   */
  switch?: boolean | null;
}

/** 白名單中的模型；efforts 為空＝不使用 effort。A whitelisted model; empty efforts = no effort. */
export interface ModelOption {
  name: string;
  efforts: string[];
}

/** 可選的 provider 與白名單。A selectable provider and its whitelist. */
export interface ProviderOption {
  id: string;
  /** 端點類型、`whisper`，或策略的 `strategy`。Endpoint type, `whisper` or `strategy`. */
  type: string;
  /** 可選的模型；空＝這個 provider 不選模型（策略）。Empty for providers without a model. */
  models: ModelOption[];
  /** 說明（策略才有）。Description, for strategies. */
  title?: string | null;
}

/** `GET /capability-routes` 的回應。Response of `GET /capability-routes`. */
export interface CapabilityRoutesResponse {
  routes: CapabilityRoute[];
  /** 能力 → 可選的 provider。Capability to its selectable providers. */
  providers: Record<string, ProviderOption[]>;
  /** 有限縮評分策略的用途鍵 → 允許的策略。Route keys restricting the strategies. */
  strategies?: Record<string, string[]>;
  /** 讀不到資料庫：各列為 `.env` 預設，暫時無法修改。DB unreadable; rows show `.env` defaults. */
  db_unavailable: boolean;
}

/** `DELETE /capability-routes/{key}/{capability}` 的回應。The delete response. */
export interface RouteDeleteResponse {
  /** 是否真的刪了一列。Whether a row was removed. */
  deleted: boolean;
  /** 刪除後的狀態；孤兒鍵刪除後或組不出狀態時為 null。The state afterwards, or null. */
  route: CapabilityRoute | null;
  /** 刪除已提交但組不出之後的狀態。The delete committed but the state could not be built. */
  route_unavailable: boolean;
}

// ============================================================================
// 知識圖譜 (Knowledge Graph)
// ============================================================================

/**
 * 知識圖譜節點。標準圖譜的節點只有 `id`、`note_id`、`note_type`、`label`（與宣告了副標時的
 * `translation`）；關聯圖譜另有 `group`、`val`、`pos`、`status`，幽靈節點沒有 `note_id`。主題樹的卡片節點
 * 也有 `status`（學習狀態；queue 不明時為 null）。
 * Knowledge graph node; relation-graph nodes carry more keys.
 */
export interface GraphNode {
  id: string;
  label?: string;
  note_id?: number | null;
  note_type?: string;
  group?: number;
  val?: number;
  translation?: string;
  pos?: string;
  status?: string | null;
  /** 主題樹：`root` 根、`card` 卡片、`deck` 沒有對應卡的子牌組。Topic tree node kind. */
  kind?: 'root' | 'card' | 'deck';
  /** 主題樹：卡片所在的牌組，或牌組節點本身。The deck of the card, or the deck itself. */
  deck?: string | null;
  /** 主題樹：點了要進入的子牌組；沒有子節點時為 null。The deck to enter, or null. */
  child_deck?: string | null;
  /** 主題樹：直接在它底下的節點數（收起時也有）。Direct children, also when folded. */
  child_count?: number;
  /** 主題樹：第幾層（根為 0）。The level, root being 0. */
  depth?: number;
  /** 主題樹：卡片可用的標題（不能當子牌組名時為 null）。The card's usable title. */
  title?: string | null
  /** 主題樹：卡片的情境提示（提示文字用）。The card's prompt. */
  prompt?: string;
  /** 主題樹：同一層有標題相同的卡，這張不擁有子牌組。Shares its title with an earlier card. */
  duplicate_title?: boolean;
}

/** 知識圖譜連線。Knowledge graph link. */
export interface GraphLink {
  source: string;
  target: string;
  label?: string;
  relation_id?: number;
}

/** 知識圖譜完整資料（`GET /handlers/{name}/graph`）。Complete knowledge graph data. */
export interface GraphData {
  nodes: GraphNode[];
  links: GraphLink[];
  /** 可選的名稱欄位；關聯圖譜為空陣列。Label fields to choose from. */
  label_fields: string[];
  /** 實際採用的名稱欄位；null 表示顯示 nid。The label field used, or null for the note ID. */
  label_field: string | null;
}

// ============================================================================
// 卡片瀏覽 (Card Browse)
// ============================================================================

/** 卡片的學習狀態（後端 `study_status`，由 Anki queue 判斷）。A card's study status. */
export type StudyStatus = 'new' | 'learning' | 'review' | 'suspended';

/** 清單中的一張卡（`GET /cards`）。A card in the browse list. */
export interface CardSummary {
  card_id: number;
  note_id: number;
  /** 所在牌組的完整名稱（`::` 分層）。Full deck name. */
  deck_name: string;
  model_name: string;
  /** 卡片模板序號（0 起算）。Template ordinal. */
  ord: number;
  /**
   * 欄位名 → 原始值，依筆記類型的欄位順序（JSON 物件的鍵序；欄位名是整數字串時 JS 會把它
   * 排到前面）。Raw field values in note-type order.
   */
  fields: Record<string, string>;
  /** 學習狀態；Anki 的 queue 不明時為 null（不畫色點）。The study status, or null when unknown. */
  status: StudyStatus | null;
}

/** 一頁卡片。A page of cards. */
export interface CardPage {
  cards: CardSummary[];
  total: number;
  page: number;
  page_size: number;
}

/** 單一卡片與 Anki 渲染好的卡面（`GET /cards/{card_id}`）。A card with its rendered faces. */
export interface CardView extends CardSummary {
  /** 正面 HTML（含 `<style>` 與模板腳本；播放標記已換成 `data-anki-sound` 按鈕）。Front HTML. */
  question: string;
  /** 背面 HTML（模板用 `{{FrontSide}}` 時含正面）。Back HTML. */
  answer: string;
}

// ============================================================================
// 關聯 (Relations)
// ============================================================================

/** 建立卡片關聯的請求 DTO。Request DTO for creating a card relation. */
export interface CardRelationCreate {
  source_note_id: number | null;
  target_note_id: number | null;
  relation_type: string;
  source_label: string;
  target_label: string;
}

// ============================================================================
// 儀表板 (Dashboard)
// ============================================================================

/** 儀表板某個區塊讀不到的原因。Why a dashboard section could not be read. */
export interface DashboardSectionError {
  /** 沒有回應、Anki 拒絕了請求、逾時、程式錯誤（詳見後端 log）。No answer, rejected, timeout, or a bug. */
  code: 'ANKI_UNREACHABLE' | 'ANKI_ERROR' | 'TIMEOUT' | 'INTERNAL';
  message: string;
}

/** 儀表板的一個區塊：讀到時有 `data`，讀不到時有 `error`，兩者只會有一個。One dashboard section. */
export type DashboardSection<T> =
  | { ok: true; data: T; error: null }
  | { ok: false; data: null; error: DashboardSectionError };

/** 一個數字與列出這些卡片的 Anki 搜尋語句（卡片頁的 `q`）。A number and its search. */
export interface DashboardCount {
  count: number;
  query: string;
}

/**
 * 今天到期（數量已套用每日上限；搜尋語句不套，卡片頁可能列出更多）與今天已複習。
 * Today's due counts (after the daily limits; the searches are not limited) and reviews done.
 */
export interface DashboardToday {
  new: DashboardCount;
  learn: DashboardCount;
  review: DashboardCount;
  /** 今天的複習次數；搜尋語句列出今天答過的卡。Reviews today; the search lists cards answered today. */
  reviewed: DashboardCount;
}

/** 依排程狀態分的卡片數，六項互斥。Cards by scheduling state. */
export interface DashboardCardStates {
  new: DashboardCount;
  learn: DashboardCount;
  young: DashboardCount;
  mature: DashboardCount;
  suspended: DashboardCount;
  /** 不屬於以上任何一類的卡；正常為 0。Cards in none of the above. */
  other: number;
}

/** 一種卡片類型依排程狀態的卡片數（分法同 `DashboardCardStates`）。One type's cards by state. */
export interface DashboardTypeStates {
  new: number;
  learn: number;
  young: number;
  mature: number;
  suspended: number;
}

/**
 * 一種卡片類型在各項數量中佔多少；`handler` 為 null 是「其他」。各類型彼此不重疊，加起來就是整個收藏。
 * One card type's share of every count; the types do not overlap and add up to the collection.
 */
export interface DashboardTypeRow {
  handler: string | null;
  title: string;
  /** 筆記數；`query` 是這個類型的搜尋語句。The notes, with the type's search. */
  notes: DashboardCount;
  cards: number;
  states: DashboardTypeStates;
  added_7: number;
  added_30: number;
}

/** 一個頂層牌組（含子牌組）。One top-level deck. */
export interface DashboardDeckRow {
  name: string;
  cards: number;
  /** 今天還剩的新卡、學習中與複習卡（已套用每日上限）。Due today, after the limits. */
  due: number;
}

/** 筆記與卡片數量。Note and card counts. */
export interface DashboardCounts {
  notes: number;
  cards: number;
  states: DashboardCardStates;
  added_7: DashboardCount;
  added_30: DashboardCount;
  by_type: DashboardTypeRow[];
  by_deck: DashboardDeckRow[];
}

/** 某一天的複習次數。Reviews on one day. */
export interface DashboardReviewDay {
  /** `YYYY-MM-DD`。 */
  date: string;
  count: number;
}

/** 最近 30 天的複習趨勢，舊的在前、今天在最後。The review trend, today last. */
export interface DashboardReviews {
  days: DashboardReviewDay[];
  total: number;
  average: number;
  /** 連續有複習的天數（今天還沒複習時算到昨天）。The current streak. */
  streak: number;
}

/**
 * 同步失敗的原因：要人工處理 `full_sync`（需要全量同步或衝突）、`not_logged_in`（沒登入 AnkiWeb）；
 * 連不上 AnkiConnect `unreachable`（含代理回 502 之類）、沒有在時間內回應 `timeout`；其他 `failed`。
 * Why a sync failed.
 */
export type DashboardSyncFailureKind = 'full_sync' | 'not_logged_in' | 'unreachable' | 'timeout' | 'failed';

/** 同步結果的種類：成功 `ok` 或失敗的原因。The sync outcome kind. */
export type DashboardSyncKind = 'ok' | DashboardSyncFailureKind;

/** 最後一次 AnkiWeb 同步；`ok` 與 `kind` 一定一致。The last AnkiWeb sync; `ok` always agrees with `kind`. */
export type DashboardSyncStatus =
  | { at: string; ok: true; kind: 'ok'; error: null }
  | { at: string; ok: false; kind: DashboardSyncFailureKind; error: string };

/**
 * 某一種模型呼叫（文字 LLM 或語音評分）能不能用，依後端啟動以來真實呼叫的結果（不另外發測試請求）。
 * Whether one kind of model call works, from real calls since the backend started.
 */
export interface DashboardCallStatus {
  /** 最近一次成功的時間（ISO 8601，`APP_TIMEZONE`）；還沒有時為 null。The latest success. */
  last_success_at: string | null;
  /** 最近一次失敗的時間；還沒有時為 null。The latest failure. */
  last_failure_at: string | null;
  /** 最近一次失敗的錯誤訊息第一行。The latest failure's first error line. */
  last_error: string | null;
  /** 失敗的對象（例如模型標籤）；只在滑過時顯示。What failed, for the tooltip only. */
  last_failure_source: string | null;
  /** 最近一次呼叫是否失敗（失敗晚於成功）。Whether the latest call failed. */
  failing: boolean;
  /** 全域設定目前不能用的原因（套件沒裝、`.env` 設定錯誤）。Why the global setting cannot be used. */
  problem: string | null;
}

/** 後端與它依賴的服務的狀態。The backend and its services. */
export interface DashboardSystem {
  /** 本機執行時為 `unknown`。`unknown` for local runs. */
  git_sha: string;
  /** `kind`：連不上 `unreachable`、沒有回應 `timeout`、回應內容不對 `error`。Why it could not be reached. */
  anki:
    | { reachable: true; kind: 'ok'; version: number; latency_ms: number; error: null }
    | { reachable: false; kind: 'unreachable' | 'timeout' | 'error'; version: null; latency_ms: null; error: string };
  /** 後端啟動後還沒同步過時為 null。null if no sync since the backend started. */
  last_sync: DashboardSyncStatus | null;
  database: { reachable: boolean; error: string | null };
  text_llm: DashboardCallStatus;
  speech_eval: DashboardCallStatus;
  /** 讀不到模型設定（無法檢查 `problem`）的原因；正常為 null。Why the model settings could not be read. */
  llm_settings_error: string | null;
}

/** 等著使用者處理的事。Things waiting for the user. */
export interface DashboardPending {
  /** 沒有或讀不到時為 null。null when there is none or it could not be read. */
  draft: { handler: string; title: string; status: DraftStatus } | null;
  /** 草稿讀不到的原因；正常為 null。Why the draft could not be read. */
  draft_error: string | null;
  /** 頑固卡要讀 Anki，所以自己是一個區塊。Leech cards, a section of its own. */
  leeches: DashboardSection<DashboardCount>;
}

/** `GET /dashboard` 的回應。The dashboard response. */
export interface DashboardResponse {
  /** 算出的時間（可能來自 60 秒快取；草稿每次重新讀）。When it was computed; the draft is always fresh. */
  generated_at: string;
  today: DashboardSection<DashboardToday>;
  counts: DashboardSection<DashboardCounts>;
  reviews: DashboardSection<DashboardReviews>;
  system: DashboardSystem;
  pending: DashboardPending;
}
