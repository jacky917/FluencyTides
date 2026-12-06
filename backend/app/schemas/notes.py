"""Request and response models of the handler and note API.

Handler 與筆記 API 的請求、回應模型（handlers 計畫書 §4）。

See §4 of the handlers plan.

詳見 handlers 計畫書 §4。
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# =============================================================================
# GET /handlers
# =============================================================================


class OperationOut(BaseModel):
    """Whether an operation is offered.

    一項操作是否開放。

    When it is not offered, ``reason`` always has a value.

    不開放時 ``reason`` 必有值。
    """

    supported: bool
    reason: str | None = None


class CreateCapabilityOut(OperationOut):
    """The create capability (D2).

    建卡能力（D2）。
    """

    channels: list[Literal["web", "tg", "script"]] = Field(
        description="實際能從哪些管道建立：含 web 可選；非空但不含 web 反灰並顯示 reason；空陣列不顯示"
    )
    flow: Literal["form", "preview"] | None = None
    deck: Literal["selected", "fixed"] | None = None
    fixed_deck: str | None = None
    note_type: str | None = Field(default=None, description="建卡建出的筆記類型")


class GraphCapabilityOut(OperationOut):
    """The graph capability.

    圖譜能力。

    ``links`` means the graph has relation links; ``layout`` is how the frontend lays it out (``"tree"`` is the
    topic tree of cards and child decks).

    ``links`` 表示有關聯連線；``layout`` 是前端的排版方式（``"tree"`` 是卡片與子牌組的主題樹）。
    """

    links: bool = False
    layout: Literal["force", "tree"] = "force"


class CapabilitiesOut(BaseModel):
    """All capabilities of a handler.

    一個 handler 的全部能力。
    """

    create: CreateCapabilityOut
    read: OperationOut
    update_fields: OperationOut
    update_json: OperationOut = Field(description="網頁以表單編輯 JSON 欄位（格式見 json_field_specs）")
    delete: OperationOut
    actions: list[str]
    graph: GraphCapabilityOut
    search: OperationOut = Field(description="網頁卡片頁的欄位搜尋（欄位按鈕見 search_fields）")
    fill: OperationOut = Field(description="網頁的「AI 整理」：一段描述經 LLM 整理成建議，編輯、勾選後寫入（目前只有人脈卡）")


class HandlerInfo(BaseModel):
    """One item of ``GET /handlers`` (§4.1).

    ``GET /handlers`` 的一項（§4.1）。
    """

    name: str
    title: str
    note_types: list[str] = Field(description="這個 handler 負責的筆記類型")
    capabilities: CapabilitiesOut
    create_schema: dict[str, Any] | None = Field(
        description="網頁建卡表單的 JSON Schema；不開放、不是表單流程或 Anki 連不上時為 null"
    )
    draft_schema: dict[str, Any] | None = Field(
        default=None,
        description="網頁預覽流程的草稿表單（JSON Schema）：送到 POST /handlers/{name}/draft；沒有這個流程時為 null",
    )
    json_fields: list[str] = Field(description="JSON 欄位：建卡表單不列、不能直接修改、網頁唯讀顯示")
    json_field_specs: dict[str, "JsonFieldSpecOut"] = Field(
        default_factory=dict, description="能以表單編輯的 JSON 欄位：標題與每一筆的 JSON Schema"
    )
    card_sections: dict[str, list[str]] = Field(
        default_factory=dict, description="卡面各區塊的「+」（深連結 psec）對應的欄位，鍵是模板用的區塊代號"
    )
    action_schemas: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description=(
            "網頁能呼叫的具名動作（POST /handlers/{name}/notes/{id}/actions/{action}）的參數 JSON Schema，不含 action；"
            "只給 TG 的動作不列"
        ),
    )
    media_fields: dict[str, Literal["audio", "image"]] = Field(
        description=(
            "媒體欄位 → 種類：網頁的欄位彈窗顯示上傳元件，修改時只能填 POST /media 命名格式的檔名、原值或空白。"
            "建卡表單看 create_schema 的 x-ui（只有標準建立會自動標上）"
        )
    )
    search_fields: list["SearchFieldOut"] = Field(
        default_factory=list, description="欄位搜尋的欄位按鈕；不開放時為空（另有鍵 * 表示任何欄位）"
    )


class SearchFieldOut(BaseModel):
    """One field button for field search.

    欄位搜尋的一個欄位按鈕。
    """

    key: str
    title: str


class JsonFieldSpecOut(BaseModel):
    """A JSON field that can be edited with a form (json_field_editor plan D2).

    一個能以表單編輯的 JSON 欄位（json_field_editor 計畫 D2）。
    """

    title: str
    item_schema: dict[str, Any] = Field(description="每一筆的 JSON Schema，前端依它產生表單")
    reorder: Literal["manual", "segmented", "fixed"] = Field(
        description=(
            "怎麼調順序：manual＝編輯器的上移、下移，和整欄一起儲存；segmented＝卡面分段顯示，一筆只能在自己那一段裡"
            "移動，每移一次呼叫 move_item；fixed＝卡面自己排（例如依時間），不能手動調"
        ),
    )
    segments: list[str] = Field(description="段名，依卡面的順序；不是 segmented 時為空")
    time_keys: list[str] = Field(description="記那一筆時間的鍵（「改時間」用）；沒有時為空")


# =============================================================================
# 筆記
# =============================================================================


class NoteField(BaseModel):
    """A field, in note-type order.

    一個欄位（依筆記類型的順序）。
    """

    name: str
    value: str


class NoteDetail(BaseModel):
    """A single note (§4.3).

    單一筆記（§4.3）。

    Handlers of grouped cards attach related data after reading, so extra keys
    are allowed.

    成組卡片的 handler 讀取之後會多附相關資料，所以允許額外的鍵。
    """

    model_config = ConfigDict(extra="allow")

    note_id: int
    note_type: str
    tags: list[str]
    cards: list[int]
    fields: list[NoteField]


class Permission(BaseModel):
    """Whether an action is allowed on this note.

    對這張筆記能不能做某件事。

    When it is not allowed, ``reason`` always has a value.

    不允許時 ``reason`` 必有值。
    """

    allowed: bool
    reason: str | None = None


class NotePermissions(BaseModel):
    """The permissions attached to the generic read (D4).

    通用讀取附上的權限（D4）。
    """

    update_fields: Permission
    update_json: Permission
    delete: Permission


class JsonFieldState(BaseModel):
    """The current content of a JSON field (json_field_editor plan D3).

    一個 JSON 欄位目前的內容（json_field_editor 計畫 D3）。
    """

    items: list[Any] = Field(description="解析好的清單；欄位壞掉時為空")
    fingerprints: list[str] = Field(
        description=(
            "每一筆的指紋（和 items 一一對應，與人脈卡模板的算法相同）：找卡面連結指的那一筆、呼叫動作時用。"
            "指紋可能重複，要和序號一起用"
        ),
    )
    version: str = Field(description="欄位原始字串的雜湊；寫入時送回，用來偵測別處的修改")
    error: str | None = Field(description="欄位壞掉時的原因（這時不能編輯）")
    segments: list[str | None] | None = Field(
        None,
        description=(
            "每一筆在卡面上屬於哪一段（和 items 一一對應，段名見 json_field_specs 的 segments；不屬於任何一段的為 null）。"
            "不分段的清單、欄位壞掉時為 null"
        ),
    )


class CardToggleState(BaseModel):
    """One card-face switch and whether it is on (card_face_deep_links plan D4).

    一個卡面開關與它目前是開是關（card_face_deep_links 計畫書 D4）。

    Switch it with the ``set_toggle`` action (``name``, ``field``, ``on``); the tags behind it stay with the backend.

    以 ``set_toggle`` 動作（``name``、``field``、``on``）切換；背後的標籤只有後端知道。
    """

    name: str = Field(description="開關的鍵，例如 text_unmasked、hidden")
    title: str = Field(description="開關的名稱")
    field: str | None = Field(description="針對哪個欄位；整張筆記一個開關時為 null")
    on: bool = Field(description="目前是否打開")


class GenericNoteDetail(NoteDetail):
    """The generic read, ``GET /notes/{note_id}``, with the responsible handler and the permissions.

    ``GET /notes/{note_id}``：附上負責的 handler 與權限。
    """

    handler: str | None = Field(description="負責的 handler；沒有 handler 負責這種筆記類型時為 null")
    permissions: NotePermissions
    json_fields: dict[str, JsonFieldState] = Field(
        default_factory=dict,
        description="JSON 欄位（handler 的 JSON_FIELDS 與 JSON_FIELD_SPECS）目前的內容；能以表單編輯的看 json_field_specs",
    )
    toggles: list[CardToggleState] = Field(
        default_factory=list, description="卡面開關（handler 宣告的；有欄位的開關每個欄位一筆）"
    )


class NoteActionResponse(GenericNoteDetail):
    """The note after a named action, with the sync warning (card_face_deep_links plan D3).

    具名動作之後的筆記與同步提醒（card_face_deep_links 計畫書 D3）。
    """

    sync_warning: str | None = Field(description="同步 AnkiWeb 失敗時的提醒；資料仍已寫入")


class AvatarOut(BaseModel):
    """One built-in speaker avatar of speaking cards.

    口說卡的一個內建說話者頭像。

    TG users' custom photos are not listed (they stay selectable on TG only).

    不含 TG 使用者的自訂照片（那些只在 TG 能選）。
    """

    filename: str = Field(description="頭像檔名：加音檔時填進 avatar；圖檔用 GET /avatars/{filename} 讀")
    speaker: str = Field(description="預設的說話者名稱（檔名去掉副檔名）")


class DraftRef(BaseModel):
    """The draft a note is created from, with the version that was read.

    從草稿建卡時指出是哪一份草稿。

    The ID and the version always come as a pair; a version mismatch returns 409.

    ID 與版本一定成對（版本不符回 409）。
    """

    id: str = Field(description="草稿 ID")
    version: int = Field(description="讀到的草稿版本")


class CreateNoteRequest(BaseModel):
    """The body of ``POST /handlers/{name}/notes`` (§4.2).

    ``POST /handlers/{name}/notes``（§4.2）。
    """

    deck: str = Field(min_length=1, description="牌組；handler 的建卡牌組為 fixed 時忽略，不存在時自動建立")
    note_type: str = Field(description="必須是該 handler 的 create.note_type")
    params: dict[str, Any] = Field(
        default_factory=dict,
        description="建立參數：標準建立是 {欄位名: 值}；覆寫建立的 handler 依 create_schema",
    )
    tags: list[str] = Field(
        default_factory=list,
        description="使用者加的標籤（不能有空白、不能是系統標籤、最多 20 個）；建卡後另外加上",
    )
    draft: DraftRef | None = Field(
        default=None,
        description="從預覽流程的草稿建立時帶上：建立成功後草稿清空；省略時是填表建卡（server_drafts 計畫書 D7）",
    )


class TagCount(BaseModel):
    """A tag and how many notes use it.

    一個標籤與使用次數。
    """

    tag: str
    count: int


class SuggestedTag(BaseModel):
    """A tag suggested with a draft.

    草稿建議的標籤。
    """

    tag: str
    existing: bool = Field(description="這種卡片是否用過這個標籤（false 表示建卡時會新增一個標籤）")


class CreateNoteResponse(BaseModel):
    """The result of creating notes.

    建卡結果。
    """

    note_ids: list[int] = Field(description="一律是陣列（外語糾錯一次建母卡與多張子卡）")
    deck: str = Field(description="實際建立的牌組")
    sync_warning: str | None = Field(
        description="建立後要注意的事（加標籤失敗、建立後的後續處理例如刪舊卡失敗、同步 AnkiWeb 失敗），"
        "以換行分隔；卡片仍已建立"
    )


class UpdateNoteRequest(BaseModel):
    """The body of ``PATCH /handlers/{name}/notes/{note_id}`` (§4.4); send only the changed fields.

    ``PATCH /handlers/{name}/notes/{note_id}``（§4.4）：只送有變的欄位。
    """

    fields: dict[str, str]


class UpdateNoteResponse(NoteDetail):
    """The full note after the update, with the sync warning.

    修改後的完整筆記與同步提醒。
    """

    sync_warning: str | None


class DeleteNoteResponse(BaseModel):
    """The result of a delete (§4.5).

    刪除結果（§4.5）。
    """

    sync_warning: str | None


class GraphResponse(BaseModel):
    """The response of ``GET /handlers/{name}/graph`` (§4.6).

    ``GET /handlers/{name}/graph``（§4.6）。

    The shapes of nodes and links depend on the handler (standard single nodes
    or a relation graph).

    節點與連線的形狀依 handler 而定（標準單點或關聯圖譜）。
    """

    nodes: list[dict[str, Any]]
    links: list[dict[str, Any]]
    label_fields: list[str] = Field(description="可選的名稱欄位；關聯圖譜為空陣列")
    label_field: str | None = Field(description="實際採用的名稱欄位；null 表示顯示 nid")


class DeckInfo(BaseModel):
    """One item of ``GET /decks`` (the same as the former ``/handlers/decks``).

    ``GET /decks`` 的一項（與原本的 ``/handlers/decks`` 相同）。
    """

    deck_name: str
    deck_id: int


class CreateDeckRequest(BaseModel):
    """The create-deck request, ``POST /decks`` (deck_create plan §5.3).

    ``POST /decks``：新增牌組（deck_create 計畫書 §5.3）。
    """

    name: str = Field(description="牌組全名；以 :: 分層，可一次建多層。每一層前後的空白會去掉")


class CreateDeckResponse(BaseModel):
    """The response of ``POST /decks``.

    ``POST /decks`` 的回應。
    """

    deck_name: str = Field(description="Anki 裡實際的牌組名稱（整理後），前端用它選取新牌組")
    deck_id: int
    sync_warning: str | None = Field(default=None, description="同步 AnkiWeb 失敗時的提醒；牌組仍已建立")


class MediaUploadResponse(BaseModel):
    """The response of ``POST /media`` (media_upload plan D2).

    ``POST /media`` 的回應（media_upload 計畫書 D2）。
    """

    filename: str = Field(
        description="後端產生的檔名：填進媒體欄位，建卡或修改成功時以這個名字存進 Anki（在那之前只在後端暫存區）"
    )
    kind: Literal["audio", "image"]
    size: int = Field(description="檔案大小（位元組）；轉檔過的是轉檔後的大小")


class UpdateJsonRequest(BaseModel):
    """The body of ``PUT /handlers/{name}/notes/{note_id}/json/{field}``, which sends the whole field.

    ``PUT /handlers/{name}/notes/{note_id}/json/{field}``：整欄送出（json_field_editor 計畫 D4）。

    See json_field_editor plan D4.

    詳見 json_field_editor 計畫 D4。
    """

    items: list[dict[str, Any]] = Field(description="整個清單，依顯示順序")
    version: str = Field(description="讀取時拿到的版本")


class UpdateJsonResponse(JsonFieldState):
    """This field after writing, with the sync warning.

    寫入後的這一欄與同步提醒。
    """

    sync_warning: str | None = Field(description="寫入後同步 AnkiWeb 失敗時的提醒；資料仍已寫入")


class SearchCondition(BaseModel):
    """One search condition: a field-button key and a keyword.

    一個搜尋條件：欄位按鈕的鍵與關鍵字。
    """

    field: str = Field(max_length=64, description="欄位按鈕的鍵；* 表示任何欄位")
    value: str = Field(max_length=200, description="關鍵字（照字面比對、部分符合）")


class SearchQueryRequest(BaseModel):
    """The field-search conditions, combined with AND.

    欄位搜尋的條件（條件之間是「且」）。
    """

    conditions: list[SearchCondition] = Field(default_factory=list, max_length=20)


class SearchQueryResponse(BaseModel):
    """The assembled Anki query.

    組好的 Anki 查詢。
    """

    query: str = Field(description="交給卡片清單搜尋的 Anki 查詢")


# json_field_specs、search_fields 用到後面才定義的模型
HandlerInfo.model_rebuild()


class TTSStyleControlsOut(BaseModel):
    """The reading-style controls of one voice (tts_emotion plan §4.7).

    一個角色的念法控制項（tts_emotion 計畫書 §4.7）。
    """

    kind: str = Field(description="念法的格式，例如 voicepeak；生成時 style.kind 要填這個")
    controls: dict[str, Any] = Field(
        description="引擎自訂的控制項。voicepeak：emotions[{id,label}]、emotion_range{min,max,default,step}、"
        "parameters[{id,label,min,max,default,step,display{min,max,default,step}}]（speed、pitch、pause、volume）。"
        "parameters 的 min、max、default、step 是引擎原本的數值；念法裡的參數值用 display 的刻度"
        "（-100～+100、0 是預設），滑桿要用 display"
    )


class TTSVoiceOut(BaseModel):
    """One voice the "AI 語音" dialog can choose (tts_voicepeak plan §4.6).

    「AI 語音」對話框可以選的一個角色（tts_voicepeak 計畫書 §4.6）。
    """

    id: str = Field(description="完整的角色 ID：<引擎 ID>:<角色 ID>，例如 voicepeak:maki；生成時填進 voice")
    name: str = Field(description="角色名；存進卡片時當說話者")
    avatar: str = Field(description="以角色名命名的內建頭像檔名（GET /avatars/{filename}）；沒有時是空字串")
    starred: bool = Field(description="是否標星號（TTS_DEFAULT_VOICES 設定的常用角色）；標星號的排在後面")
    style: TTSStyleControlsOut | None = Field(
        default=None, description="這個角色可以調的念法；不支援念法（或暫時讀不到）時是 null"
    )


class TTSChoiceResponse(BaseModel):
    """The response of ``GET …/notes/{note_id}/tts``: what the position reads and which voices can read it.

    ``GET …/notes/{note_id}/tts`` 的回應：這個位置要念什麼，以及哪些角色能念。
    """

    text: str = Field(description="要念的文字（純文字）")
    sentences: list[str] = Field(description="切好的句子，依序；念法的 segments 與它一一對應")
    language: Literal["ZH", "JA", "EN"]
    voices: list[TTSVoiceOut] = Field(
        min_length=1, description="能念這個語言的角色，依顯示順序：沒標星號的在前、標星號的在後；不會是空的"
    )
    default_voice: str = Field(description="預設（預先選好的）角色的完整 ID：第一個標星號的角色")


class TTSStyleRequest(BaseModel):
    """The body of ``POST …/notes/{note_id}/tts/style``: which position and voice to recommend a reading style for.

    ``POST …/notes/{note_id}/tts/style`` 的 body：要為哪個位置、哪個角色推薦念法。
    """

    model_config = ConfigDict(extra="forbid")

    field_name: str = Field(
        min_length=1, max_length=64, description="音檔要寫進的欄位，和深連結上的一樣（例如 References_JA）"
    )
    index: str = Field(default="none", min_length=1, max_length=8, description="深連結上的位置：none、last、數字或語言碼")
    voice: str = Field(
        max_length=80,
        pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,31}:\S.*$",
        description="完整的角色 ID：<引擎 ID>:<角色 ID>（GET …/tts 的 voices[].id）",
    )


class TTSStyleResponse(BaseModel):
    """The response of ``POST …/notes/{note_id}/tts/style``.

    ``POST …/notes/{note_id}/tts/style`` 的回應。
    """

    style: dict[str, Any] = Field(
        description="推薦的念法，格式同生成時的 style。voicepeak：{kind, segments:[{emotions:{id:強度}, speed, pitch, "
        "pause, volume}]}，segments 與 sentences 一一對應，emotions 只列不是 0 的；speed、pitch、pause、volume "
        "是 -100～+100 的顯示刻度（0 是預設；後端換算，可能帶小數）"
    )
    reason: str = Field(description="LLM 的簡短說明（繁體中文）；可能是空字串")


class TTSSynthesizeRequest(TTSStyleRequest):
    """The body of ``POST …/notes/{note_id}/tts``.

    ``POST …/notes/{note_id}/tts`` 的 body。
    """

    style: dict[str, Any] | None = Field(
        default=None,
        description="念法（選填）：POST …/tts/style 的 style，或使用者調過的版本；kind 要和角色的 style.kind 一樣。"
        "voicepeak 的 segments 要和 sentences 一樣多，speed、pitch、pause、volume 用 -100～+100 的顯示刻度"
        "（0 是預設，後端換回引擎值），可以省略（＝預設）。沒給時用預設的念法",
    )


class TTSSynthesizeResponse(BaseModel):
    """The response of ``POST …/notes/{note_id}/tts``: the clip waits in the staging area like an upload.

    ``POST …/notes/{note_id}/tts`` 的回應：音檔像上傳一樣在暫存區等著。

    Save it with ``POST …/actions/add_audio`` (``audio`` = ``filename``, plus ``speaker`` and ``avatar``).

    用 ``POST …/actions/add_audio`` 存進卡片（``audio`` 填 ``filename``，再帶 ``speaker`` 與 ``avatar``）。
    """

    filename: str = Field(description="暫存區的檔名（mp3）；GET /media/{filename} 可以試聽")
    kind: Literal["audio"] = "audio"
    size: int = Field(ge=1)
    speaker: str = Field(description="角色名，存檔時填進 speaker")
    avatar: str = Field(description="角色的內建頭像，存檔時填進 avatar；沒有時是空字串")
