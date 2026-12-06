"""Task handlers REST API router module.

Task Handlers REST API 路由模組。

Handlers plan D5, §4.

- ``GET    /handlers``: every handler, its capabilities, and its card creation form
- ``POST   /handlers/{name}/drafts``: web preview flow; start generating a draft in the background
  (202, server_drafts plan)
- ``POST   /handlers/{name}/fill``: the web "AI 整理"; start organizing a description in the background (202,
  person_llm_fill plan)
- ``POST   /handlers/{name}/notes``: create cards (201), optionally with the user's tags and a draft ID
- ``GET    /handlers/{name}/tags``: tags this kind of card has used, with counts (for autocomplete and
  suggestions)
- ``GET    /handlers/{name}/notes/{note_id}``: read through the handler
- ``PATCH  /handlers/{name}/notes/{note_id}``: update fields
- ``PUT    /handlers/{name}/notes/{note_id}/json/{field}``: write a whole JSON field (json_field_editor
  plan)
- ``POST   /handlers/{name}/notes/{note_id}/actions/{action}``: run a named action (card_face_deep_links plan
  D3)
- ``POST   /handlers/person_profile/notes/{note_id}/topics``: "AI 分析與話題" for a person card (card_face_deep_links
  plan D6)
- ``POST   /handlers/{name}/search-query``: build an Anki query from field searches
- ``DELETE /handlers/{name}/notes/{note_id}``: delete
- ``GET    /handlers/{name}/graph``: graph

Every endpoint goes through ``NoteService`` (capability check, note ownership check, sync after
writes) and never calls a handler directly. Business errors are turned into
``{"error_code", "message"}`` by the global handler (D6); create parameter validation failures are
FastAPI's standard 422 with ``loc`` ``["body", "params", field]``. Generic note reading and the deck
list are in ``app/api/notes.py``; reading, updating, retrying, and discarding drafts are in
``app/api/drafts.py``.

Card creation and generation from the web page first go through the site-wide create slot
(``CreateSession``): only one draft or one card being created at a time. Telegram and local scripts
do not go through here (server_drafts plan D2, D10).

``{name}`` names a creator for ``/drafts``, ``/fill`` and ``POST /notes``, and a handler everywhere else
(handler/creator split plan, ``handler_note_type_split_FEAT_2026-11-28.md``, D7). Every creator is named after the handler it is
listed under, so one name serves both; ``GET /handlers`` lists one entry per handler with its creator's
creation capabilities merged in.

handlers 計畫書 D5、§4。

- ``GET    /handlers``                             所有 handler、能力與建卡表單
- ``POST   /handlers/{name}/drafts``                 網頁預覽流程：開始在背景生成草稿（202，server_drafts 計畫書）
- ``POST   /handlers/{name}/fill``                   網頁的「AI 整理」：開始在背景整理一段描述（202，person_llm_fill 計畫書）
- ``POST   /handlers/{name}/notes``                  建卡（201），可帶使用者的標籤與草稿 ID
- ``GET    /handlers/{name}/tags``                   這種卡片用過的標籤與次數（自動完成、推薦用）
- ``GET    /handlers/{name}/notes/{note_id}``        handler 讀取
- ``PATCH  /handlers/{name}/notes/{note_id}``        修改欄位
- ``PUT    /handlers/{name}/notes/{note_id}/json/{field}``  整欄寫入 JSON 欄位（json_field_editor 計畫）
- ``POST   /handlers/{name}/notes/{note_id}/actions/{action}``  執行具名動作（card_face_deep_links 計畫書 D3）
- ``POST   /handlers/person_profile/notes/{note_id}/topics``  人脈卡的「AI 分析與話題」（card_face_deep_links 計畫書 D6）
- ``POST   /handlers/{name}/search-query``           欄位搜尋組成 Anki 查詢
- ``DELETE /handlers/{name}/notes/{note_id}``        刪除
- ``GET    /handlers/{name}/graph``                  圖譜

全部經過 ``NoteService``（能力檢查、筆記歸屬檢查、寫入後同步），不直接呼叫 handler。業務錯誤由全域
handler 轉成 ``{"error_code", "message"}``（D6）；建立參數驗證失敗是 FastAPI 標準的 422，``loc`` 為
``["body", "params", 欄位]``。通用的筆記讀取與牌組清單在 ``app/api/notes.py``，草稿的讀取、修改、
重試與廢棄在 ``app/api/drafts.py``。

網頁的建卡與生成先經過全站的建卡槽位（``CreateSession``）：同一時間只有一份草稿或一張建立中的卡片。
TG 與本機腳本不經過這裡（server_drafts 計畫書 D2、D10）。

``/drafts``、``/fill`` 與 ``POST /notes`` 的 ``{name}`` 是 creator 名稱，其他端點是 handler 名稱
（handler 拆分計畫書 ``handler_note_type_split_FEAT_2026-11-28.md`` D7）。每個 creator 都和它列在底下的 handler 同名，
所以同一個名稱兩邊通用；``GET /handlers`` 每個 handler 一筆，併入它的 creator 的建卡能力。
"""

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, status
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from app.core import clock
from app.core.auth import verify_api_key
from app.core.dependencies import get_note_service
from app.core.exceptions import NoteNotOwnedByHandlerError
from app.core.template_engine import TemplateEngineError
from app.schemas.card import ErrorResponse
from app.schemas.drafts import DraftOut, StartDraftRequest
from app.schemas.llm.person_profile import LLMPersonTopicsResult
from app.schemas.person_fill import StartFillRequest
from app.schemas.notes import (
    CreateNoteRequest,
    CreateNoteResponse,
    DeleteNoteResponse,
    GraphResponse,
    HandlerInfo,
    NoteActionResponse,
    NoteDetail,
    SearchQueryRequest,
    SearchQueryResponse,
    TagCount,
    TTSChoiceResponse,
    TTSStyleRequest,
    TTSStyleResponse,
    TTSSynthesizeRequest,
    TTSSynthesizeResponse,
    UpdateJsonRequest,
    UpdateJsonResponse,
    UpdateNoteRequest,
    UpdateNoteResponse,
)
from app.services import person_profile_fill, person_profile_topics
from app.services.create_session import CreateSession, get_create_session
from app.services.note_service import NoteService

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/handlers",
    tags=["Handlers"],
    dependencies=[Depends(verify_api_key)],
)

_NOT_FOUND = {404: {"model": ErrorResponse, "description": "handler 或筆記不存在"}}
_REFUSED = {400: {"model": ErrorResponse, "description": "操作不開放、筆記不歸這個 handler、欄位不能修改或不存在"}}
_ANKI_ERROR = {502: {"model": ErrorResponse, "description": "AnkiConnect 連不上或回傳錯誤"}}
_SESSION_BUSY = "已經有一份草稿或一張建立中的卡片（CREATE_SESSION_BUSY）；回應附上目前的草稿 draft"
_DUPLICATE_FOUND = (
    "Anki 已有同一張卡（DUPLICATE_FOUND，例如外語糾錯的同一句原文），回應附上舊卡 duplicate；"
    "帶 duplicate_decision 重送才會生成"
)
_DRAFT_STATE = "草稿不能建立（DRAFT_BUSY）或版本不是最新的（DRAFT_VERSION_CONFLICT）；回應附上目前的草稿 draft"


@router.get(
    "",
    response_model=list[HandlerInfo],
    summary="列出所有 handler 與能力",
    description="能力是 handler 層級的開關；標準建立的表單向 Anki 查欄位即時產生，Anki 連不上時該項為 null。",
)
async def list_handlers(note_service: NoteService = Depends(get_note_service)) -> list[dict[str, object]]:
    """Return every handler, in registration order.

    回傳所有 handler，依註冊順序。

    Args:
        note_service: the note service
            筆記服務

    Returns:
        each handler's information, capabilities, and creation form
        每個 handler 的資訊、能力與建卡表單
    """
    return await note_service.list_handlers()


@router.post(
    "/{handler_name}/notes",
    response_model=CreateNoteResponse,
    status_code=status.HTTP_201_CREATED,
    summary="透過 handler 建卡",
    responses={
        **_REFUSED,
        404: {"model": ErrorResponse, "description": "handler 不存在，或帶的草稿已不在（DRAFT_NOT_FOUND）"},
        409: {"model": ErrorResponse, "description": f"首欄位重複；{_SESSION_BUSY}；{_DRAFT_STATE}"},
        422: {"description": "筆記類型不能建立（ErrorResponse），或參數驗證失敗（detail）"},
        **_ANKI_ERROR,
    },
)
async def create_note(
    handler_name: str,
    body: CreateNoteRequest,
    note_service: NoteService = Depends(get_note_service),
    session: CreateSession = Depends(get_create_session),
) -> dict[str, object]:
    """Create notes, then sync and wait for the sync to finish.

    建卡，寫入後同步並等它完成。

    Before writing, the site-wide create slot is claimed: with ``draft``, that draft is switched to
    being created; otherwise the slot must be empty. On success the slot is cleared; on failure the
    draft goes back to ready (server_drafts plan D2, D7). An error raised by ``NoteService.create``
    after it has written to Anki (or a cancelled request) also counts as a failure, and the draft goes
    back to ready (plan §11.4).

    寫入前先佔用全站的建卡槽位：帶 ``draft`` 時把那份草稿改成建立中，否則槽位必須是空的；
    成功後清空槽位，失敗時草稿退回可建立（server_drafts 計畫書 D2、D7）。``NoteService.create`` 在寫入
    Anki 之後才拋錯（或請求被取消）也算失敗，草稿會退回可建立（計畫書 §11.4）。

    ``begin_create`` is deliberately outside the ``try``: when claiming fails, ``finish_create`` must
    not be called, or it would touch someone else's draft.

    ``begin_create`` 刻意放在 ``try`` 外面：佔用失敗時不能呼叫 ``finish_create``，否則會動到別人的草稿。

    Args:
        handler_name: the handler to create through
            負責建卡的 handler
        body: the deck, note type, parameters, tags, and optional draft
            牌組、筆記類型、參數、標籤與可選的草稿
        note_service: the note service
            筆記服務
        session: the site-wide create session
            全站共用的建卡工作階段

    Returns:
        the creation result
        建卡結果

    Raises:
        CreateSessionBusyError: if the create slot is not available (see ``CreateSession.begin_create``)
            若建卡槽位不允許（見 ``CreateSession.begin_create``）
        DraftBusyError: if the create slot is not available (see ``CreateSession.begin_create``)
            若建卡槽位不允許（見 ``CreateSession.begin_create``）
        DraftNotFoundError: if the create slot is not available (see ``CreateSession.begin_create``)
            若建卡槽位不允許（見 ``CreateSession.begin_create``）
        DraftVersionConflictError: if the create slot is not available (see
            ``CreateSession.begin_create``)
            若建卡槽位不允許（見 ``CreateSession.begin_create``）
        RequestValidationError: if the create parameters fail validation; ``loc`` is prefixed with
            ``body``, ``params`` so the front end can map errors to form fields
            若建立參數驗證失敗；``loc`` 前面接上 ``body``、``params``，前端可以把錯誤對到表單欄位
    """
    draft_id, version = (body.draft.id, body.draft.version) if body.draft else (None, None)
    claimed = await session.begin_create(handler_name, draft_id, version)
    created = False
    try:
        result = await note_service.create(handler_name, body.deck, body.note_type, body.params, tags=body.tags)
        created = True
        return result
    except ValidationError as exc:
        raise RequestValidationError(_params_errors(exc)) from exc
    except asyncio.CancelledError:
        logger.warning("建卡請求被取消，Anki 可能已寫入；草稿 %s 退回可建立", claimed)
        raise
    finally:
        await session.finish_create(claimed, created=created)


def _params_errors(exc: ValidationError) -> list[dict[str, object]]:
    """Convert parameter validation errors to FastAPI's 422 shape.

    參數驗證錯誤轉成 FastAPI 的 422 形狀。

    ``loc`` is prefixed with ``body``, ``params`` (so the front end can map errors back to form
    fields). A ``ValidationError`` raised inside an endpoint is not turned into a 422 by FastAPI
    automatically; raise ``RequestValidationError`` instead.

    ``loc`` 前面接上 ``body``、``params``（前端對回表單欄位）。端點內拋的 ValidationError 不會被
    FastAPI 自動轉成 422，要改拋 RequestValidationError。

    Args:
        exc: the validation error of the parameters
            參數的驗證錯誤

    Returns:
        the errors with the prefixed ``loc``
        ``loc`` 已接上前綴的錯誤串列
    """
    return [
        {**error, "loc": ("body", "params", *error["loc"])}
        for error in exc.errors(include_url=False, include_context=False)
    ]


@router.get(
    "/{handler_name}/tags",
    response_model=list[TagCount],
    summary="這種卡片用過的標籤",
    description="依使用次數排序，排除系統標籤（建卡固定加的、流程標記用的、LLM:: 開頭的等）。",
    responses={**_REFUSED, **_NOT_FOUND, **_ANKI_ERROR},
)
async def list_tags(handler_name: str, note_service: NoteService = Depends(get_note_service)) -> list[dict[str, object]]:
    """Return the tags this kind of card has used, with counts.

    回傳這種卡片用過的標籤與次數。

    Args:
        handler_name: the handler whose cards to inspect
            要查看其卡片的 handler
        note_service: the note service
            筆記服務

    Returns:
        the tags with their counts
        標籤與次數
    """
    return await note_service.tags(handler_name)


@router.post(
    "/{handler_name}/drafts",
    response_model=DraftOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="網頁預覽流程：開始在背景生成建卡草稿",
    description=(
        "驗證輸入後立刻回 202，LLM 在背景生成；結果用 GET /drafts/current 讀。全站同一時間只有一份草稿，"
        "已經有草稿時回 409 CREATE_SESSION_BUSY。只生成、不寫入 Anki。"
    ),
    responses={
        **_REFUSED,
        **_NOT_FOUND,
        409: {"model": ErrorResponse, "description": f"{_SESSION_BUSY}；{_DUPLICATE_FOUND}"},
        422: {"description": "輸入驗證失敗（detail）"},
    },
)
async def start_draft(
    handler_name: str,
    body: StartDraftRequest,
    note_service: NoteService = Depends(get_note_service),
    session: CreateSession = Depends(get_create_session),
) -> dict[str, object]:
    """Start generating a draft.

    開始生成草稿。

    Duplicates (for example the same original sentence in a foreign-language correction) are checked
    only when the slot is empty: when a draft already exists, ``session.start`` returns 409 anyway, so
    there is no need to query Anki first.

    槽位是空的才查重複（例如外語糾錯的同一句原文）：已經有草稿時 ``session.start`` 本來就會回 409，
    不必先查 Anki。

    Args:
        handler_name: the handler that generates the draft
            負責生成草稿的 handler
        body: the input parameters and optional duplicate decision
            輸入參數與可選的重複卡處理決定
        note_service: the note service
            筆記服務
        session: the site-wide create session
            全站共用的建卡工作階段

    Returns:
        the new draft; the LLM generates in the background
        新的草稿；LLM 在背景生成

    Raises:
        DuplicateFoundError: if Anki already has the same card and no decision has been made yet (D10.2)
            若 Anki 已有同一張卡，還沒決定怎麼處理（D10.2）
        RequestValidationError: if the input fails validation; ``loc`` is prefixed with ``body``,
            ``params``
            若輸入驗證失敗；``loc`` 前面接上 ``body``、``params``
    """
    try:
        parameters = note_service.validate_draft_input(handler_name, body.params)
    except ValidationError as exc:
        raise RequestValidationError(_params_errors(exc)) from exc
    if session.snapshot() is None:
        parameters = await note_service.resolve_draft_duplicate(handler_name, parameters, body.duplicate_decision)
    return await session.start(handler_name, parameters, lambda p: note_service.generate_draft(handler_name, p))


@router.post(
    "/{handler_name}/fill",
    response_model=DraftOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="網頁的「AI 整理」：開始在背景整理一段描述",
    description=(
        "驗證輸入後立刻回 202，LLM 在背景把描述整理成建議；結果用 GET /drafts/current 讀，編輯、勾選後以 "
        "POST /drafts/{id}/apply 寫入。帶 note_id 是補這張卡，不帶是建新卡（要帶 deck）。和預覽建卡共用全站一份"
        "草稿，已經有草稿時回 409 CREATE_SESSION_BUSY。只整理、不寫入 Anki。"
    ),
    responses={
        **_REFUSED,
        **_NOT_FOUND,
        409: {"model": ErrorResponse, "description": _SESSION_BUSY},
        422: {"description": "輸入驗證失敗（detail）"},
    },
)
async def start_fill(
    handler_name: str,
    body: StartFillRequest,
    note_service: NoteService = Depends(get_note_service),
    session: CreateSession = Depends(get_create_session),
) -> dict[str, object]:
    """Start organizing a description into proposals for "AI 整理".

    開始把描述整理成「AI 整理」的建議。

    Args:
        handler_name: the handler; only person cards offer it
            handler；目前只有人脈卡開放
        body: the description, and the card to add to or the deck of a new card
            描述，以及要補的卡或建新卡的牌組
        note_service: the note service
            筆記服務
        session: the site-wide create session
            全站共用的建卡工作階段

    Returns:
        the new draft; the LLM organizes in the background
        新的草稿；LLM 在背景整理

    Raises:
        CreateSessionBusyError: if a draft already exists
            若已經有一份草稿
        HandlerNotFoundError: if the handler does not exist
            若 handler 不存在
        HandlerOperationUnsupportedError: if the handler does not offer "AI 整理"
            若 handler 沒有開放「AI 整理」
    """
    note_service.require_fill(handler_name)
    parameters = person_profile_fill.draft_input(body.text, body.note_id, body.deck)
    card_service = note_service.card_service
    return await session.start(handler_name, parameters, lambda p: person_profile_fill.generate(card_service, p))


@router.get(
    "/{handler_name}/notes/{note_id}",
    response_model=NoteDetail,
    summary="透過 handler 讀取筆記",
    description="成組卡片的 handler 之後會附上整組；目前都是單一筆記，與 GET /notes/{note_id} 的欄位相同。",
    responses={**_REFUSED, **_NOT_FOUND, **_ANKI_ERROR},
)
async def read_note(
    handler_name: str,
    note_id: int,
    note_service: NoteService = Depends(get_note_service),
) -> dict[str, object]:
    """Read a note through its handler.

    透過 handler 讀取筆記。

    Args:
        handler_name: the handler the note belongs to
            筆記所屬的 handler
        note_id: the Anki note ID
            Anki 筆記 ID
        note_service: the note service
            筆記服務

    Returns:
        the note's details
        筆記內容
    """
    return await note_service.read(handler_name, note_id)


@router.patch(
    "/{handler_name}/notes/{note_id}",
    response_model=UpdateNoteResponse,
    summary="修改筆記欄位",
    description="只送有變的欄位；回傳修改後的完整筆記與同步提醒。",
    responses={**_REFUSED, **_NOT_FOUND, **_ANKI_ERROR},
)
async def update_note(
    handler_name: str,
    note_id: int,
    body: UpdateNoteRequest,
    note_service: NoteService = Depends(get_note_service),
) -> dict[str, object]:
    """Update a note's fields.

    修改筆記欄位。

    Args:
        handler_name: the handler the note belongs to
            筆記所屬的 handler
        note_id: the Anki note ID
            Anki 筆記 ID
        body: only the fields that changed
            只含有變的欄位
        note_service: the note service
            筆記服務

    Returns:
        the full note after the update, with a sync warning
        修改後的完整筆記與同步提醒
    """
    return await note_service.update_fields(handler_name, note_id, body.fields)


@router.put(
    "/{handler_name}/notes/{note_id}/json/{field_name}",
    response_model=UpdateJsonResponse,
    summary="整欄寫入 JSON 欄位",
    description="送出整個清單與讀取時的版本；別處改過時回 409，某一筆格式不對時回 422（loc 指到第幾筆的哪個鍵）。",
    responses={
        **_REFUSED,
        **_NOT_FOUND,
        409: {"model": ErrorResponse, "description": "這一欄在別處被改過"},
        422: {"description": "某一筆格式不對（detail）"},
        **_ANKI_ERROR,
    },
)
async def update_json_field(
    handler_name: str,
    note_id: int,
    field_name: str,
    body: UpdateJsonRequest,
    note_service: NoteService = Depends(get_note_service),
) -> dict[str, object]:
    """Write a whole JSON field, then sync.

    整欄寫入 JSON 欄位，寫入後同步。

    Args:
        handler_name: the handler the note belongs to
            筆記所屬的 handler
        note_id: the Anki note ID
            Anki 筆記 ID
        field_name: the JSON field to write
            要寫入的 JSON 欄位
        body: the whole list and the version read earlier
            整個清單與讀取時的版本
        note_service: the note service
            筆記服務

    Returns:
        the write result
        寫入結果

    Raises:
        RequestValidationError: if an item is malformed; ``loc`` is prefixed with ``body``, ``items``
            若某一筆格式不對；``loc`` 前面接上 ``body``、``items``
    """
    try:
        return await note_service.update_json(handler_name, note_id, field_name, list(body.items), body.version)
    except ValidationError as exc:
        errors = [
            {**error, "loc": ("body", "items", *error["loc"])}
            for error in exc.errors(include_url=False, include_context=False)
        ]
        raise RequestValidationError(errors) from exc


_TTS_ERRORS = {
    409: {"model": ErrorResponse, "description": "連結指的那一筆回答不在了（JSON_ITEM_CHANGED）"},
    413: {"model": ErrorResponse, "description": "合成的語音轉成 mp3 後超過音檔上限（MEDIA_TOO_LARGE，只有生成會遇到）"},
    422: {
        "model": ErrorResponse,
        "description": "這個位置不能念或沒有文字、這個語言沒有角色、角色念不了這個語言（TTS_NOT_SUPPORTED、TTS_NO_TEXT）、"
        "語音服務拒絕這段文字（TTS_REJECTED），或轉 mp3 失敗（MEDIA_CONVERT_FAILED）",
    },
    429: {"model": ErrorResponse, "description": "語音服務太忙或額度用完（TTS_RATE_LIMITED、TTS_QUOTA）"},
    502: {
        "model": ErrorResponse,
        "description": "語音服務出錯（TTS_UPSTREAM）、AnkiConnect 連不上，或欄位解析不了（ANKI_FIELD_CORRUPTED）",
    },
    503: {
        "model": ErrorResponse,
        "description": "連不上語音服務、引擎設定有誤（TTS_UNREACHABLE、TTS_CONFIG、TTS_OUTCOME_UNKNOWN），"
        "或後端沒有 ffmpeg（MEDIA_CONVERTER_UNAVAILABLE）",
    },
    504: {"model": ErrorResponse, "description": "語音服務太久沒回應（TTS_TIMEOUT）"},
}


@router.get(
    "/{handler_name}/notes/{note_id}/tts",
    response_model=TTSChoiceResponse,
    summary="AI 語音：要念的文字與可選的角色",
    description=(
        "卡面「AI 語音」按鈕（ttsaudio-{field}-{index}-{Card_ID}）對應的位置要念什麼、是哪種語言，以及能念這個語言的角色"
        "（預設角色排第一）。不送任何合成請求。"
    ),
    responses={**_REFUSED, **_NOT_FOUND, **_TTS_ERRORS},
)
async def get_tts_choice(
    handler_name: str,
    note_id: int,
    field_name: str = Query(min_length=1, description="音檔要寫進的欄位，和深連結上的一樣"),
    index: str = Query(default="none", min_length=1, max_length=8, description="深連結上的位置"),
    note_service: NoteService = Depends(get_note_service),
) -> dict[str, object]:
    """Return what a card position reads aloud and the voices that can read it.

    回傳卡片某個位置要念的文字，以及能念的角色。

    Args:
        handler_name: the handler the note belongs to
            筆記所屬的 handler
        note_id: the Anki note ID
            Anki 筆記 ID
        field_name: the field the audio goes into
            音檔要寫進的欄位
        index: the slot index from the link
            連結上的位置
        note_service: the note service
            筆記服務

    Returns:
        the text, its language, the voices and the default voice
        文字、語言、角色與預設角色
    """
    return await note_service.tts_choice(handler_name, note_id, field_name, index)


@router.post(
    "/{handler_name}/notes/{note_id}/tts",
    response_model=TTSSynthesizeResponse,
    status_code=status.HTTP_201_CREATED,
    summary="AI 語音：生成到暫存區",
    description=(
        "用一個角色合成這個位置的文字，轉成 mp3 放進上傳暫存區（24 小時），不寫進 Anki。"
        "試聽用 GET /media/{filename}；存進卡片用 POST …/actions/add_audio，audio 填 filename，"
        "speaker、avatar 填回應裡的值。一句通常幾秒到十幾秒，語音服務排隊時會更久（最多約 10 分鐘）。"
        "帶 style 時依念法合成：voicepeak 有情緒、音高、停頓或音量時走細調合成，約需一分鐘；只調語速時仍走一般合成。"
        "角色沒有念法時回 422 TTS_NOT_SUPPORTED；style 不合角色或句數時回 422 TTS_REJECTED；"
        "語音服務拒收念法的參數時回 TTS_CONFIG。"
    ),
    responses={**_REFUSED, **_NOT_FOUND, **_TTS_ERRORS},
)
async def synthesize_tts(
    handler_name: str,
    note_id: int,
    body: TTSSynthesizeRequest,
    note_service: NoteService = Depends(get_note_service),
) -> dict[str, object]:
    """Synthesize a card position into the staging area.

    把卡片某個位置合成到暫存區。

    Args:
        handler_name: the handler the note belongs to
            筆記所屬的 handler
        note_id: the Anki note ID
            Anki 筆記 ID
        body: the field, the slot index, the voice and, optionally, the reading style
            欄位、位置、角色，以及可選的念法
        note_service: the note service
            筆記服務

    Returns:
        the staged file name, its size, and the speaker and avatar for ``add_audio``
        暫存檔名、大小，以及給 ``add_audio`` 的說話者與頭像
    """
    return await note_service.tts_synthesize(
        handler_name, note_id, body.field_name, body.index, body.voice, body.style
    )


@router.post(
    "/{handler_name}/notes/{note_id}/tts/style",
    response_model=TTSStyleResponse,
    summary="AI 語音：請 AI 推薦念法",
    description=(
        "請 LLM（用途鍵 tts.style）依卡片的情境推薦這個角色逐句怎麼念（voicepeak：情緒與語速、音高、停頓、音量）。"
        "不合成、不寫入；把回應的 style（使用者可以再調）放進 POST …/tts 的 style 生成。約幾秒到半分鐘。"
        "LLM 服務本身的失敗保留它自己的錯誤代碼（LLM_*）與狀態碼；網頁收到時就退回預設的念法。"
    ),
    responses={
        **_REFUSED,
        **_NOT_FOUND,
        **_TTS_ERRORS,
        422: {
            "model": ErrorResponse,
            "description": "這個位置不能念、角色沒有念法（TTS_NOT_SUPPORTED、TTS_NO_TEXT），或 LLM 回傳的格式不符"
            "（LLM_GENERATION_FAILED）",
        },
        500: {"model": ErrorResponse, "description": "提示詞模板有誤（重試也沒有用）"},
    },
)
async def recommend_tts_style(
    handler_name: str,
    note_id: int,
    body: TTSStyleRequest,
    note_service: NoteService = Depends(get_note_service),
) -> dict[str, object]:
    """Ask the LLM for a reading style for one card position and voice, without synthesizing.

    請 LLM 為某個卡片位置與角色推薦念法，不合成。

    LLM failures keep their own error codes and status codes (``LLM_*``); the web then falls back to the default
    reading (plan D6).

    LLM 失敗保留自己的錯誤代碼與狀態碼（``LLM_*``）；網頁就退回預設的念法（計畫書 D6）。

    Args:
        handler_name: the handler the note belongs to
            筆記所屬的 handler
        note_id: the Anki note ID
            Anki 筆記 ID
        body: the field, the slot index and the voice
            欄位、位置與角色
        note_service: the note service
            筆記服務

    Returns:
        the style (the engine's JSON with ``kind``) and the LLM's reason
        念法（引擎的 JSON，帶 ``kind``）與 LLM 的理由

    Raises:
        TemplateEngineError: if a prompt template is broken (500; logged with the traceback)
            若提示詞模板有誤（500；記下完整堆疊）
    """
    try:
        return await note_service.tts_style(handler_name, note_id, body.field_name, body.index, body.voice)
    except TemplateEngineError:
        # The global handler logs one warning line; a broken template fails every retry, so keep the traceback to
        # find which one.
        # 全域 handler 只記一行 warning；模板壞了重試也沒用，要留堆疊才查得到是哪個模板
        logger.exception("AI 語音念法推薦：提示詞模板有誤（note %s，%s）", note_id, body.voice)
        raise


@router.post(
    "/{handler_name}/notes/{note_id}/actions/{action}",
    response_model=NoteActionResponse,
    summary="執行具名動作",
    description=(
        "body 是動作參數，不含 action（動作在網址上）。網頁能呼叫的動作與各自參數的 JSON Schema 見 GET /handlers 的"
        "action_schemas（由各 handler 的 ACTION_PARAMS 產生，已排除只給 TG 的 INTERNAL_ACTIONS，例如錄音評分寫回的"
        " add_recording；網頁呼叫它們回 400）。WEB_REQUIRED_PARAMS 列為必填，例如 delete_entry 的 expected（看到的那一筆）。"
        "媒體參數只收 POST /media 上傳的檔名（種類要對；頭像另收 GET /avatars 的內建頭像）或空白；"
        "上傳檔在動作成功時才存進 Anki，失敗時撤回。回傳修改後的完整筆記與同步提醒。"
    ),
    responses={
        **_REFUSED,
        **_NOT_FOUND,
        409: {"model": ErrorResponse, "description": "要動的那一筆已經變了或不在了（JSON_ITEM_CHANGED、JSON_LIST_EMPTY）"},
        410: {"model": ErrorResponse, "description": "用到的上傳檔已經不在暫存區（MEDIA_UPLOAD_EXPIRED）"},
        422: {
            "description": (
                "參數格式不對（detail，loc 以 body 開頭），或內容不符、媒體參數不是對的上傳（ErrorResponse，"
                "例如 INVALID_NOTE_FIELDS、MEDIA_FIELD_INVALID）"
            )
        },
        502: {"model": ErrorResponse, "description": "AnkiConnect 連不上或回傳錯誤，或要改的清單欄位解析不了（ANKI_FIELD_CORRUPTED）"},
    },
)
async def run_note_action(
    handler_name: str,
    note_id: int,
    action: str,
    body: dict[str, Any] = Body(default_factory=dict),
    note_service: NoteService = Depends(get_note_service),
) -> dict[str, object]:
    """Run a named action on a note, then sync.

    對筆記執行具名動作，寫入後同步。

    Args:
        handler_name: the handler the note belongs to
            筆記所屬的 handler
        note_id: the Anki note ID
            Anki 筆記 ID
        action: the action name
            動作名稱
        body: the action parameters
            動作參數
        note_service: the note service
            筆記服務

    Returns:
        the full note after the action, with a sync warning
        動作之後的完整筆記與同步提醒

    Only the parameter check before anything is read or written becomes a 422 here; a ``ValidationError`` raised
    later (for example while parsing Anki's reply after the write) is a server error, not "your parameters are
    wrong", so it is left to propagate.

    只有讀寫任何東西之前的參數檢查會在這裡轉成 422；之後才拋的 ``ValidationError``（例如寫入後解析 Anki 的回應）是
    伺服器的錯，不是「參數錯了」，照樣往上拋。

    Raises:
        RequestValidationError: if the body carries ``action`` or the parameters fail the action's model; ``loc``
            is prefixed with ``body``
            若 body 帶了 ``action``，或參數不符動作的模型；``loc`` 前面接上 ``body``
    """
    if "action" in body:
        raise RequestValidationError([{
            "type": "extra_forbidden", "loc": ("body", "action"), "msg": "動作名稱在網址上，body 不能帶 action",
            "input": body["action"],
        }])
    try:
        await note_service.validate_note_action(handler_name, note_id, action, body)
    except ValidationError as exc:
        # 模型的 action 由服務層填入，錯誤不會指到它；只接上 body 前綴
        errors = [
            {**error, "loc": ("body", *error["loc"])}
            for error in exc.errors(include_url=False, include_context=False)
        ]
        raise RequestValidationError(errors) from exc
    return await note_service.run_note_action(handler_name, note_id, action, body)


@router.post(
    "/person_profile/notes/{note_id}/topics",
    response_model=LLMPersonTopicsResult,
    summary="人脈卡的「AI 分析與話題」",
    description=(
        "同步呼叫 LLM（約半分鐘），回傳分析與 3–5 個話題，名字已換回。只讀不寫，不佔建卡槽位。"
        "內文遮不遮名字依卡面開關 text_unmasked。"
    ),
    responses={
        400: {"model": ErrorResponse, "description": "筆記不是人脈卡"},
        404: {"model": ErrorResponse, "description": "筆記不存在"},
        422: {"model": ErrorResponse, "description": "LLM 回傳的格式不符（LLM_GENERATION_FAILED）"},
        500: {"model": ErrorResponse, "description": "提示詞模板有誤（重試也沒有用）"},
        502: {"model": ErrorResponse, "description": "AnkiConnect 或 LLM 服務失敗（例如額度用完）"},
    },
)
async def suggest_person_topics(
    note_id: int,
    note_service: NoteService = Depends(get_note_service),
) -> LLMPersonTopicsResult:
    """Ask the LLM to analyze a person and suggest topics, without writing anything.

    請 LLM 分析一個人並推薦話題，什麼都不寫入。

    Args:
        note_id: the Anki note ID
            Anki 筆記 ID
        note_service: the note service
            筆記服務

    Returns:
        the analysis and topics, with names restored
        分析與話題，名字已換回

    Raises:
        LLMGenerationError: if the LLM reply does not match the format (422)
            若 LLM 回傳的格式不符（422）
        LLMServiceError: if the LLM call fails (502)
            若 LLM 呼叫失敗（502）
        NoteNotFoundError: if the note does not exist
            若筆記不存在
        NoteNotOwnedByHandlerError: if the note is not a person card
            若筆記不是人脈卡
        TemplateEngineError: if the prompt template is broken (500; logged with the traceback)
            若提示詞模板有誤（500；記下完整堆疊）
    """
    request = await person_profile_topics.prepare(note_service.card_service, note_id)
    if request is None:
        raise NoteNotOwnedByHandlerError("這張筆記不是人脈卡")
    try:
        return await request.suggest(clock.today())
    except TemplateEngineError:
        # 全域 handler 只記一行 warning；模板壞了重試也沒用，要留堆疊才查得到是哪個模板
        logger.exception("人脈卡話題（網頁）：提示詞模板有誤（note %s）", note_id)
        raise


@router.post(
    "/{handler_name}/search-query",
    response_model=SearchQueryResponse,
    summary="欄位搜尋組成 Anki 查詢",
    description="把「欄位按鈕＋關鍵字」的條件（條件之間是「且」）組成 Anki 查詢；不開放欄位搜尋時回 400，不能搜尋的欄位回 422。",
    responses={**_REFUSED},
)
async def build_search_query(
    handler_name: str,
    body: SearchQueryRequest,
    note_service: NoteService = Depends(get_note_service),
) -> dict[str, object]:
    """Build an Anki query from field searches without touching Anki.

    欄位搜尋組成 Anki 查詢（不碰 Anki）。

    Args:
        handler_name: the handler whose fields are searched
            要搜尋其欄位的 handler
        body: the field and keyword conditions, combined with AND
            欄位與關鍵字的條件，條件之間是「且」
        note_service: the note service
            筆記服務

    Returns:
        ``{"query": ...}`` with the Anki query
        含 Anki 查詢的 ``{"query": ...}``
    """
    query = note_service.search_query(handler_name, [(c.field, c.value) for c in body.conditions])
    return {"query": query}


@router.delete(
    "/{handler_name}/notes/{note_id}",
    response_model=DeleteNoteResponse,
    summary="刪除筆記",
    description="由 handler 刪除筆記與關聯；不開放時回 400，Anki 與關聯都不會被動到。",
    responses={**_REFUSED, **_NOT_FOUND, **_ANKI_ERROR},
)
async def delete_note(
    handler_name: str,
    note_id: int,
    note_service: NoteService = Depends(get_note_service),
) -> dict[str, object]:
    """Delete a note and its relations through its handler.

    透過 handler 刪除筆記與關聯。

    Args:
        handler_name: the handler the note belongs to
            筆記所屬的 handler
        note_id: the Anki note ID
            Anki 筆記 ID
        note_service: the note service
            筆記服務

    Returns:
        ``{"sync_warning": ...}``
        ``{"sync_warning": ...}``
    """
    return {"sync_warning": await note_service.delete(handler_name, note_id)}


@router.get(
    "/{handler_name}/graph",
    response_model=GraphResponse,
    summary="讀取 handler 的圖譜",
    responses={
        400: {"model": ErrorResponse, "description": "這個 handler 不開放圖譜"},
        **_NOT_FOUND,
        422: {"model": ErrorResponse, "description": "note_type 或 label_field 不適用"},
        **_ANKI_ERROR,
    },
)
async def read_graph(
    handler_name: str,
    deck: str | None = Query(None, description="牌組完整名稱（含子牌組）；省略為全部牌組"),
    note_type: str | None = Query(None, description="只看這個 handler 負責的其中一種筆記類型"),
    label_field: str | None = Query(None, description="節點名稱用的欄位；省略為 handler 的預設（沒宣告就是 nid）"),
    depth: int = Query(1, ge=0, le=5, description="樹狀圖譜展開的層數（0＝全部）；其他圖譜不使用"),
    note_service: NoteService = Depends(get_note_service),
) -> dict[str, object]:
    """Return the handler's graph.

    回傳 handler 的圖譜。

    Args:
        handler_name: the handler whose graph to read
            要讀取圖譜的 handler
        deck: the full deck name (subdecks included); ``None`` means all decks
            牌組完整名稱（含子牌組）；``None`` 為全部牌組
        note_type: only this one of the handler's note types; ``None`` means all of them
            只看這個 handler 負責的其中一種筆記類型；``None`` 為全部
        label_field: the field used for node names; ``None`` means the handler's default (``nid`` if
            it declares none)
            節點名稱用的欄位；``None`` 為 handler 的預設（沒宣告就是 nid）
        depth: how many levels a tree graph expands (1–5, ``0`` meaning all); other graphs ignore it
            樹狀圖譜展開的層數（1–5，``0`` 表示全部）；其他圖譜不使用
        note_service: the note service
            筆記服務

    Returns:
        the graph's nodes and edges
        圖譜的節點與邊
    """
    return await note_service.graph(handler_name, deck, note_type=note_type, label_field=label_field, depth=depth)
