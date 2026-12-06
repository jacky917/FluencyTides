"""Note service layer (handlers plan D1): every web and Telegram operation on a handler goes through here.

筆記服務層（handlers 計畫書 D1）：網頁與 TG 對 handler 的操作都經過這裡。

It takes care of what handlers and creators themselves do not: capability checks, create-parameter validation, the
"this note belongs to this handler" check, and the sync after writes. Creating cards goes through a creator
(``BaseCreator``), and everything about existing cards through the handler of their note type (``BaseHandler``);
each only cares about how to do its part (the standard implementation or its own overrides).

負責 handler 與 creator 本身不管的事：能力檢查、建立參數驗證、「筆記歸這個 handler」的檢查、寫入後同步。
建卡經過 creator（``BaseCreator``），既有卡片的一切經過它的筆記類型的 handler（``BaseHandler``）；兩者只管
自己那部分怎麼做（標準實作或各自的覆寫）。

Bare D and § numbers in this module refer to the handlers plan; the handler/creator split plan
(``handler_note_type_split_FEAT_2026-11-28.md``) is always named.

本模組裸寫的 D 與 § 編號指 handlers 計畫書；handler 拆分計畫書（``handler_note_type_split_FEAT_2026-11-28.md``）
一律寫出名稱。
"""

from __future__ import annotations

import hashlib
import html
import logging
from functools import cache
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationError, create_model

from app.core.config import settings
from app.core.exceptions import (
    AnkiFieldCorruptedError,
    DuplicateFoundError,
    FieldNotEditableError,
    HandlerOperationUnsupportedError,
    InvalidNoteFieldsError,
    JsonFieldConflictError,
    MediaFieldInvalidError,
    NoteNotOwnedByHandlerError,
    NoteTypeNotCreatableError,
    TagInvalidError,
)
from app.services.tag_rules import is_system_tag, normalize_tags

#: How many existing tags go into the prompt when generating a draft (the most used ones first).
#: 生成草稿時放進提示詞的既有標籤數（依次數取前幾個）。
MAX_PROMPT_TAGS = 50
from app.infrastructure.anki.client import AnkiConnectError
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.infrastructure.anki.search import contains_term, note_types_query, tag_term
from app.schemas.person_profile import item_fingerprint
from app.services import avatar_service
from app.services.media_commit import committed_media, staged_names
from app.services.media_names import MEDIA_KINDS, uploaded_media_kind
from app.services import tts_service
from app.services.media_service import MediaService
from app.services.media_staging import media_staging
from app.services.task_handlers.shared.tts_source import TTSSource
from app.infrastructure.tts.sentences import split_sentences
from app.services.task_handlers.base import (
    DRAFT_SYSTEM_KEYS,
    DUPLICATE_CHECK_SKIPPED_KEY,
    DuplicateDecision,
    DuplicateResolution,
    note_detail,
    note_field_values,
)
from app.services.task_handlers.capabilities import (
    ANY_FIELD_KEY,
    TAG_SEARCH_KEY,
    CreateCapability,
    CreatorCapabilities,
)
from app.services.task_handlers.registry import CreatorNotFoundError, HandlerNotFoundError, handler_registry

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.infrastructure.anki.client import AnkiClient
    from app.services.card_service import CardService
    from app.services.media_staging import MediaStaging
    from app.services.relation_service import RelationService
    from app.services.task_handlers.base import BaseHandler
    from app.services.task_handlers.capabilities import Channel, Operation
    from app.services.task_handlers.creator import BaseCreator
    from app.services.task_handlers.registry import HandlerRegistry

logger = logging.getLogger(__name__)

#: The explanation added to the create reason when Anki's fields cannot be looked up and the standard create form
#: cannot be built (R8).
#: 查不到 Anki 欄位、無法產生標準建立表單時，加在建卡原因裡的說明（R8）。
ANKI_UNREACHABLE = "無法連線 Anki，暫時無法取得建卡表單"


class NoteService:
    """Note operations shared by the web and Telegram, built once per request (or per Telegram update).

    網頁與 TG 共用的筆記操作。每個請求（或每則 TG 更新）建立一次。

    Attributes:
        card_service: the card service
            卡片服務
        relation_service: the relation service
            關聯服務
        registry: the handler registry
            handler 註冊表
        staging: the staging area of web uploads
            網頁上傳的暫存區
    """

    def __init__(
        self,
        card_service: CardService,
        relation_service: RelationService,
        registry: HandlerRegistry = handler_registry,
        staging: MediaStaging | None = None,
    ) -> None:
        """Initialize the service.

        初始化服務。

        Args:
            card_service: the card service
                卡片服務
            relation_service: the relation service
                關聯服務
            registry: the handler registry; tests may pass their own
                handler 註冊表；測試可換成自己的
            staging: the staging area of web uploads; ``None`` uses the site-wide ``media_staging``
                網頁上傳的暫存區；省略時用全站共用的 ``media_staging``
        """
        self.card_service = card_service
        self.relation_service = relation_service
        self.registry = registry
        self.staging = staging or media_staging

    @property
    def anki_client(self) -> AnkiClient:
        """The AnkiConnect client used by ``CardService``.

        ``CardService`` 用的 AnkiConnect 客戶端。
        """
        return self.card_service.anki_client

    # =========================================================================
    # 列出 handler
    # =========================================================================

    async def list_handlers(self) -> list[dict[str, object]]:
        """Return every handler's name, title, note types, capabilities, and create form (§4.1).

        回傳所有 handler 的名稱、標題、筆記類型、能力與建卡表單（§4.1）。

        One entry per handler, the shape the frontend expects: the creation part (``capabilities.create``,
        ``capabilities.fill``, ``create_schema``, ``draft_schema``) is taken from the one creator listed under it
        (at most one during the first stage of handler/creator split plan D7). A handler without a creator reports
        creation as not offered, naming the creators that produce its cards. The standard create form is
        built on the fly from Anki's field list; when Anki is unreachable, that handler's ``create_schema`` is null
        and ``create.reason`` explains why, and everything else is returned as usual (R8).

        每個 handler 一筆，就是前端要的形狀：建卡的部分（``capabilities.create``、``capabilities.fill``、
        ``create_schema``、``draft_schema``）取自列在它底下的那一個 creator（handler 拆分計畫書 D7 第一階段最多
        一個）。沒有 creator 的 handler 回報不開放建卡，並說明是哪些 creator 產出它的卡。標準建立的表單向 Anki
        查欄位即時產生；Anki 連不上時該 handler 的 ``create_schema`` 為 null、``create.reason`` 註明原因，
        其餘照常回傳（R8）。

        Returns:
            the handlers, in registration order
            handler 清單，依註冊順序
        """
        result = []
        for handler in self.registry.all_handlers():
            creator = self.registry.creator_for_handler(handler.handler_name)
            capabilities = {**handler.CAPABILITIES.to_dict(), **self._creation_capabilities(handler, creator)}
            try:
                create_schema = await self._create_schema(creator) if creator else None
            except AnkiConnectError as exc:
                logger.warning("無法取得 %s 的建卡欄位: %s", handler.handler_name, exc)
                create_schema = None
                create = dict(capabilities["create"])  # type: ignore[arg-type]
                create["reason"] = ANKI_UNREACHABLE
                capabilities["create"] = create
            result.append({
                "name": handler.handler_name,
                "title": handler.title,
                "note_types": list(handler.supported_models),
                "capabilities": capabilities,
                "create_schema": create_schema,
                "draft_schema": _draft_schema(creator) if creator else None,
                "json_fields": list(handler.JSON_FIELDS),
                "json_field_specs": json_field_specs(handler),
                "action_schemas": web_action_schemas(handler),
                "card_sections": {code: list(fields) for code, fields in handler.CARD_SECTIONS.items()},
                "media_fields": dict(handler.MEDIA_FIELDS),
                "search_fields": [
                    {"key": f.key, "title": f.title} for f in handler.search_fields()
                ] if handler.CAPABILITIES.search.supported else [],
            })
        return result

    def _creation_capabilities(self, handler: BaseHandler, creator: BaseCreator | None) -> dict[str, object]:
        """Return the creation capabilities to list with a handler in ``GET /handlers``.

        回傳 ``GET /handlers`` 裡和 handler 一起列出的建卡能力。

        Args:
            handler: the handler
                handler
            creator: the creator listed under it, or ``None`` when it has none
                列在它底下的 creator；沒有時為 ``None``

        Without a creator, the channels list ``script`` when a producing creator is a local batch script, so the
        page shows where such cards come from; the reason says so too when every producer is a script.

        沒有 creator 時，只要有產出它的 creator 是本機批次腳本，channels 就列 ``script``，讓網頁顯示這種卡從哪裡
        來；產出者全是腳本時，原因也這樣說。

        Returns:
            ``{"create", "fill"}``; without a creator, creation is not offered and the reason names the creators
            that produce the handler's cards (for example ``jp_verb_pair`` and ``jp_core_verb`` for Context cards)
            ``{"create", "fill"}``；沒有 creator 時不開放建卡，原因說明是哪些 creator 產出它的卡（例如 Context 卡的
            ``jp_verb_pair`` 與 ``jp_core_verb``）
        """
        if creator is not None:
            return creator.CAPABILITIES.to_dict()
        producers = list({
            c.creator_name: c for note_type in handler.supported_models for c in self.registry.producers_of(note_type)
        }.values())
        script_only = bool(producers) and all(c.CAPABILITIES.create.channels == ("script",) for c in producers)
        by_script = any("script" in c.CAPABILITIES.create.channels for c in producers)
        channels: tuple[Channel, ...] = ("script",) if by_script else ()
        titles = "、".join(f"「{c.title}」" for c in producers)
        if script_only:
            reason: str | None = f"由{titles}的本機批次腳本產生"
        elif producers:
            reason = f"由{titles}的建卡流程一併產生"
        else:
            reason = None
        return CreatorCapabilities(create=CreateCapability(channels=channels, reason=reason)).to_dict()

    def _creator(self, creator_name: str) -> BaseCreator:
        """Return the creator for a create URL, explaining why a handler without one cannot create there.

        回傳建卡網址的 creator；handler 存在卻沒有 creator 時，說明為什麼不能在這裡建卡。

        Create URLs carry a creator name (handler/creator split plan D7). A handler listed in ``GET /handlers``
        without a creator of the same name (for example ``jp_context``) answers like any other handler that does not
        offer creation, with the reason shown there, rather than as if it did not exist.

        建卡網址帶的是 creator 名稱（handler 拆分計畫書 D7）。``GET /handlers`` 列出、卻沒有同名 creator 的
        handler（例如 ``jp_context``），回應和其他不開放建卡的 handler 一樣，附上那裡顯示的原因，而不是當成不存在。

        Args:
            creator_name: the creator name from the URL
                網址上的 creator 名稱

        Returns:
            the creator
            creator

        Raises:
            CreatorNotFoundError: if neither a creator nor a handler has this name (a ``HandlerNotFoundError``)
                若沒有這個名稱的 creator，也沒有這個名稱的 handler（屬於 ``HandlerNotFoundError``）
            HandlerOperationUnsupportedError: if a handler has this name but no creator does
                若有這個名稱的 handler，但沒有這個名稱的 creator
        """
        try:
            return self.registry.get_creator(creator_name)
        except CreatorNotFoundError:
            try:
                handler = self.registry.get_handler(creator_name)
            except HandlerNotFoundError:
                raise CreatorNotFoundError(creator_name) from None
            create = self._creation_capabilities(handler, None)["create"]
            raise HandlerOperationUnsupportedError(str(create["reason"])) from None

    async def _create_schema(self, creator: BaseCreator) -> dict[str, object] | None:
        """Return the JSON Schema of the web create form (D3).

        回傳網頁建卡表單的 JSON Schema（D3）。

        Returns:
            the schema, or ``None`` when creation is not offered or is not a form flow
            schema；不開放或不是表單流程時為 ``None``

        Raises:
            AnkiConnectError: if looking up the fields for standard creation fails
                若標準建立查欄位失敗
        """
        create = creator.CAPABILITIES.create
        if not create.supported or create.flow != "form" or create.note_type is None:
            return None
        if creator.CREATE_PARAMS is not None:
            return creator.CREATE_PARAMS.model_json_schema()
        model = await self._standard_params_model(creator, create.note_type)
        return model.model_json_schema(by_alias=True)

    async def _standard_params_model(self, creator: BaseCreator, note_type: str) -> type[BaseModel]:
        """Return the standard create parameter model built from Anki's field list.

        回傳標準建立的參數模型。

        JSON fields are left out and media fields are marked as upload widgets, as declared by the creator's
        handler (D3, media_upload D3).

        向 Anki 查欄位，依 creator 的 handler 的宣告：JSON 欄位不列，媒體欄位標成上傳元件（D3、media_upload D3）。
        """
        names = await self.anki_client.get_model_field_names(note_type)
        handler = creator.handler
        media = tuple(sorted(handler.MEDIA_FIELDS.items()))
        return standard_params_model(note_type, tuple(names), frozenset(handler.JSON_FIELDS), media)

    # =========================================================================
    # 建立、讀取、修改、刪除
    # =========================================================================

    async def create(
        self,
        creator_name: str,
        deck: str,
        note_type: str,
        params: Mapping[str, object],
        *,
        tg_bot: str | None = None,
        tags: list[str] | None = None,
        sync: bool = True,
    ) -> dict[str, object]:
        """Create cards (§4.2).

        建卡（§4.2）。

        Steps: check the capability → validate the parameters and tags → commit the uploaded media and
        ``execute_create`` → add the tags → follow-up processing (``after_create``, for example deleting the old
        card when overwriting) → sync after writing.

        步驟：檢查能力 → 驗證參數與標籤 → 存入上傳的媒體並 ``execute_create`` → 加標籤 → 後續處理
        （``after_create``，例如覆蓋時刪舊卡）→ 寫入後同步。

        When a media field holds an uploaded file name, the file is only committed from the staging area into Anki
        here; if ``execute_create`` fails it is rolled back, Anki is as before the submission, and the staged file
        stays so the request can simply be sent again (``media_commit``).

        媒體欄位填了上傳的檔名時，那些檔案在這裡才從暫存區存進 Anki；``execute_create`` 失敗就撤回，Anki 和
        送出前一樣，暫存檔留著可以直接重送（``media_commit``）。

        Args:
            creator_name: the creator name (during the first stage of handler/creator split plan D7, the same as
                its handler's name)
                creator 名稱（handler 拆分計畫書 D7 第一階段和它的 handler 同名）
            deck: the deck; ignored when ``create.deck`` is ``fixed``
                牌組；``create.deck`` 為 ``fixed`` 時忽略
            note_type: must be ``create.note_type``
                必須是 ``create.note_type``
            params: the create parameters (note fields for standard creation; otherwise ``CREATE_PARAMS``)
                建立參數（標準建立是筆記欄位；否則是 ``CREATE_PARAMS``）
            tg_bot: the TG bot name written into the card; defaults to ``settings.TG_BOT_USERNAME``, and TG passes
                its own to override it. Used only by creators that declare ``CREATE_PARAMS``.
                寫進卡片的 TG Bot 名稱；預設 ``settings.TG_BOT_USERNAME``，TG 傳入自己的覆寫。
                只用於宣告了 ``CREATE_PARAMS`` 的 creator
            tags: the user's tags (cleaned by ``tag_rules.normalize_tags``); added separately after creation, so
                creators' create code need not care about them
                使用者加的標籤（``tag_rules.normalize_tags`` 整理）；建卡後另外加上，各 creator 的
                建卡程式不用管

        Returns:
            ``{"note_ids", "deck", "sync_warning"}``; ``sync_warning`` holds the warnings of tagging, follow-up
            processing, and sync (newline-separated)
            ``{"note_ids", "deck", "sync_warning"}``；``sync_warning`` 是加標籤、後續處理、同步的提醒（換行分隔）

        Raises:
            DuplicateCardError: if the first field is a duplicate
                若首欄位重複
            FieldMismatchError: if a field does not belong to this note type
                若欄位不屬於這個筆記類型
            FieldNotEditableError: if a JSON field was given
                若填了 JSON 欄位
            CreatorNotFoundError: if the creator does not exist (a ``HandlerNotFoundError``)
                若 creator 不存在（屬於 ``HandlerNotFoundError``）
            HandlerOperationUnsupportedError: if creation is not offered, or the name is a handler without a creator
                若不開放建卡，或這個名稱是沒有 creator 的 handler
            MediaFieldInvalidError: if a media field does not hold an uploaded file name (checked before creating)
                若媒體欄位填的不是上傳取得的檔名（建卡之前檢查）
            MediaUploadExpiredError: if an upload used is no longer in the staging area (nothing is written)
                若用到的上傳檔已不在暫存區（什麼都沒寫）
            NoteTypeNotCreatableError: if the note type is not the one that can be created
                若筆記類型不是能建立的那種
            ParentNoteInvalidError: if the chosen parent card cannot hold child cards (checked before creating)
                若選的上層卡不能放子卡（建卡之前檢查）
            TagInvalidError: if a tag is invalid (checked before creating, so no card is created)
                若標籤不合格（在建卡之前檢查，不會建出卡片）
            pydantic.ValidationError: if parameter validation fails (REST turns it into 422)
                若參數驗證失敗（REST 轉成 422）
        """
        creator = self._creator(creator_name)
        create = creator.CAPABILITIES.create
        if not create.supported:
            raise HandlerOperationUnsupportedError(create.reason or "")
        if note_type != create.note_type:
            raise NoteTypeNotCreatableError(f"「{creator.title}」只能建立 {create.note_type}，不能建立 {note_type}")
        if create.deck == "fixed" and create.fixed_deck:
            deck = create.fixed_deck

        if creator.CREATE_PARAMS is not None:
            parameters = creator.CREATE_PARAMS.model_validate(dict(params)).model_dump()
            parameters["tg_bot"] = tg_bot if tg_bot is not None else (settings.TG_BOT_USERNAME or "")
        else:
            model = await self._standard_params_model(creator, note_type)
            parameters = model.model_validate(dict(params)).model_dump(by_alias=True)

        user_tags = normalize_tags(tags or [])
        # 例如三語卡的子卡：放進上層卡的同名子牌組（在加標籤、存媒體之前決定，失敗就什麼都沒寫）
        deck = await creator.resolve_create_deck(self.card_service, deck, parameters)

        media = staged_names(parameters, _create_media_fields(creator))
        async with committed_media(self.anki_client, self.staging, media):
            note_ids = await creator.execute_create(
                self.card_service, self.relation_service, deck, note_type, parameters
            )
        tag_warning = await self._add_tags(list(note_ids), user_tags)
        # 後續處理（例如覆蓋時刪舊卡）在同步之前：刪除也在這一次同步推上 AnkiWeb
        try:
            after_warning = await creator.after_create(self.card_service, parameters, list(note_ids))
        except Exception:  # noqa: BLE001 - 卡片已寫入：不能報成建立失敗，否則草稿退回可建立、使用者會再建一組
            logger.exception("%s 建卡後的後續處理失敗（note_ids=%s）", creator_name, list(note_ids))
            after_warning = "⚠️ 卡片已建立，但建立後的後續處理失敗（例如沒刪掉要覆蓋的舊卡），請到 Cards 頁確認。"
        # 一次寫好幾筆的呼叫端（AI 整理）最後才同步一次
        sync_text = await self.sync_after_write() if sync else None
        warning = "\n".join(w for w in (tag_warning, after_warning, sync_text) if w) or None
        return {"note_ids": list(note_ids), "deck": deck, "sync_warning": warning}

    async def _add_tags(self, note_ids: list[int], tags: list[str]) -> str | None:
        """Add the user's tags after creation.

        建卡後加上使用者的標籤。

        On failure the cards already exist, so a warning is returned instead of raising (so the user does not think
        creation failed and create them again).

        失敗時卡片已建立，回傳提醒而不拋錯（避免使用者以為沒建成而重建）。
        """
        if not tags or not note_ids:
            return None
        try:
            await self.anki_client.add_tags(note_ids, " ".join(tags))
        except AnkiConnectError as exc:
            logger.warning("筆記 %s 加標籤 %s 失敗: %s", note_ids, tags, exc)
            return f"卡片已建立，但標籤沒加上（{'、'.join(tags)}）：{exc}"
        return None

    async def tags(self, handler_name: str) -> list[dict[str, object]]:
        """Return the tags used by this handler's note types, with counts (for autocomplete and LLM suggestions).

        回傳這個 handler 的筆記類型用過的標籤與次數（自動完成與 LLM 推薦用）。

        Args:
            handler_name: the handler name
                handler 名稱

        Returns:
            ``[{"tag", "count"}]``, most used first (ties in case-insensitive order), system tags excluded
            ``[{"tag", "count"}]``，依次數排序（同次數依不分大小寫的字母順序），排除系統標籤

        Raises:
            HandlerNotFoundError: if the handler does not exist
                若 handler 不存在
            HandlerOperationUnsupportedError: if reading is not offered
                若不開放讀取
        """
        handler = self.registry.get_handler(handler_name)
        _require(handler.CAPABILITIES.read)
        note_ids = await self.anki_client.find_notes(note_types_query(list(handler.supported_models)))
        notes = await self.anki_client.get_notes_info(note_ids) if note_ids else []
        counts: dict[str, int] = {}
        for note in notes:
            for tag in note.tags:
                if not is_system_tag(tag):
                    counts[tag] = counts.get(tag, 0) + 1
        ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0].casefold()))
        return [{"tag": tag, "count": count} for tag, count in ranked]

    def validate_draft_input(self, creator_name: str, params: Mapping[str, object]) -> dict[str, object]:
        """Validate the draft input of the web preview flow (server_drafts plan D4).

        網頁預覽流程的草稿輸入：檢查能力 → 以 ``DRAFT_PARAMS`` 驗證（server_drafts 計畫書 D4）。

        It checks the capability, then validates with ``DRAFT_PARAMS``. It is called inside the request so errors go
        straight back to the web page; the validated input is then handed to :meth:`generate_draft` in the
        background.

        在請求裡呼叫，錯誤直接回給網頁；驗證過的輸入再交給背景的 ``generate_draft``。

        Args:
            creator_name: the creator name
                creator 名稱
            params: the draft input (``DRAFT_PARAMS``)
                草稿輸入（``DRAFT_PARAMS``）

        Returns:
            the validated input
            驗證後的輸入

        Raises:
            CreatorNotFoundError: if the creator does not exist (a ``HandlerNotFoundError``)
                若 creator 不存在（屬於 ``HandlerNotFoundError``）
            HandlerOperationUnsupportedError: if there is no web preview flow
                若沒有網頁的預覽流程
            pydantic.ValidationError: if input validation fails (REST turns it into 422)
                若輸入驗證失敗（REST 轉成 422）
        """
        creator = self._creator(creator_name)
        if creator.DRAFT_PARAMS is None or _draft_schema(creator) is None:
            raise HandlerOperationUnsupportedError(f"「{creator.title}」沒有網頁的預覽建卡流程")
        return creator.DRAFT_PARAMS.model_validate(dict(params)).model_dump()

    def require_fill(self, creator_name: str) -> None:
        """Check that the creator offers the web "AI 整理" (``person_llm_fill`` plan).

        確認 creator 開放網頁的「AI 整理」（``person_llm_fill`` 計畫書）。

        Args:
            creator_name: the creator name
                creator 名稱

        Raises:
            CreatorNotFoundError: if the creator does not exist (a ``HandlerNotFoundError``)
                若 creator 不存在（屬於 ``HandlerNotFoundError``）
            HandlerOperationUnsupportedError: if it does not offer "AI 整理"
                若沒有開放「AI 整理」
        """
        creator = self._creator(creator_name)
        if not creator.CAPABILITIES.fill.supported:
            raise HandlerOperationUnsupportedError(f"「{creator.title}」沒有開放 AI 整理")

    async def resolve_draft_duplicate(
        self,
        creator_name: str,
        parameters: dict[str, object],
        decision: DuplicateDecision | None,
        *,
        previous: DuplicateResolution | None = None,
    ) -> dict[str, object]:
        """Check for a duplicate before generating a draft (server_drafts plan D10.2).

        生成草稿之前查重複（server_drafts 計畫書 D10.2）。

        When there is a duplicate and no decision yet, it stops here without calling the LLM.

        - System keys already in the input (``DRAFT_SYSTEM_KEYS``) are always removed first; what this check finds
          is what counts.
        - When there is a duplicate and a decision has been made (overwrite, allow duplicate), the decision and the
          old card's ID are put into the input (``DuplicateResolution``) and stored in the draft, and
          ``execute_draft`` later turns them into create parameters. Without a duplicate no decision is carried.
        - ``previous`` (the decision of the last attempt, when retrying) is reused only if this check finds the
          **same** old card: if it is a different one, the user must look and decide again; an "overwrite" for card
          A must not be applied to card B the user has never seen.
        - When the Anki query fails, the check is skipped and generation goes ahead, and the reason is recorded in
          the input (``DUPLICATE_CHECK_SKIPPED_KEY``) so the web page can warn; if it really is a duplicate,
          creation is stopped by Anki's first-field check (409 ``DUPLICATE_CARD``), and the web page can switch to
          allowing the duplicate and create again.

        Currently only expression correction implements ``find_draft_duplicate``; every other creator never finds a
        duplicate.

        有重複又還沒決定時擋下，不呼叫 LLM。

        - 輸入裡原有的系統鍵（``DRAFT_SYSTEM_KEYS``）一律先拿掉，以這次查到的為準。
        - 有重複而且已經決定（覆蓋、允許重複）時，把決定與舊卡 ID 放進輸入（``DuplicateResolution``），存在草稿裡，
          ``execute_draft`` 再轉成建立參數。沒有重複時不帶決定。
        - ``previous``（重試時上一次的決定）只在這次查到的還是**同一張**舊卡時沿用：換了一張就要使用者重新看過、
          重新決定，不能把對 A 卡的「覆蓋」套到沒看過的 B 卡上。
        - Anki 查詢失敗時略過檢查照常生成，並在輸入記下原因（``DUPLICATE_CHECK_SKIPPED_KEY``）讓網頁提醒；
          真的重複時，建卡會被 Anki 的首欄位檢查擋下（409 ``DUPLICATE_CARD``），網頁可以改成允許重複再建。

        目前只有外語糾錯實作了 ``find_draft_duplicate``，其他 creator 一律查不到重複。

        Args:
            creator_name: the creator name
                creator 名稱
            parameters: the input validated by ``validate_draft_input``
                ``validate_draft_input`` 驗證過的輸入
            decision: the user's decision after seeing the old card this time; ``None`` on the first submission
                使用者這次看過舊卡後的決定；第一次送出時為 ``None``
            previous: the decision stored in the draft last time (when retrying)
                上一次存在草稿裡的決定（重試時）

        Returns:
            the input to store in the draft
            要存進草稿的輸入

        Raises:
            DuplicateFoundError: if there is a duplicate and no decision yet (the response includes the old card)
                若有重複、還沒決定（回應附上舊卡）
        """
        creator = self._creator(creator_name)
        clean = {k: v for k, v in parameters.items() if k not in DRAFT_SYSTEM_KEYS}
        try:
            duplicate = await creator.find_draft_duplicate(self.card_service, clean)
        except AnkiConnectError as exc:
            logger.warning("生成草稿前查重複失敗，略過檢查（creator=%s, input=%r）：%s", creator_name, clean, exc)
            return {**clean, DUPLICATE_CHECK_SKIPPED_KEY: f"無法確認 Anki 是否已有同一張卡（{exc}）"}
        if duplicate is None:
            return clean
        note_id = int(str(duplicate["note_id"]))
        if decision is None and previous is not None and previous.note_id == note_id:
            decision = previous.decision
        if decision is None:
            raise DuplicateFoundError("Anki 已有同一張卡：要覆蓋舊卡、另建新卡，還是取消？", duplicate)
        return DuplicateResolution(decision, note_id).into_input(clean)

    async def generate_draft(self, creator_name: str, parameters: dict[str, object]) -> dict[str, object]:
        """Ask the LLM to generate a draft (nothing is written to Anki).

        請 LLM 生成草稿（不寫入 Anki）。

        The input must first go through :meth:`validate_draft_input`. This runs in the background
        (``CreateSession``) long after the request has ended: it uses only the AnkiConnect singleton (through
        ``self.anki_client`` and ``card_service``, to look up existing tags and the creator's ``draft_context``) and
        the handler registry, and ``execute_draft`` takes no service. ``relation_service`` must not be used here: it
        is bound to the request's DB session, which is closed once the response is sent (server_drafts plan D4,
        §11.1). An Anki failure while reading the tags or the context only leaves them out.

        輸入要先經 ``validate_draft_input``。在背景執行（``CreateSession``），請求早已結束：只用到
        AnkiConnect 單例（經 ``self.anki_client`` 與 ``card_service``，查既有標籤與 creator 的 ``draft_context``）
        與 handler 註冊表，``execute_draft`` 不接任何服務。不能在這裡用 ``relation_service``：它綁著請求的 DB
        session，回應送出後就關閉了（server_drafts 計畫書 D4、§11.1）。讀標籤或情境時 Anki 失敗，只是不提供那部分。

        Args:
            creator_name: the creator name
                creator 名稱
            parameters: the validated draft input
                驗證過的草稿輸入

        Returns:
            ``{"params": draft of the create parameters, "suggested_tags": [{"tag", "existing"}]}``; invalid and
            system tags are removed from the suggestions, and a tag differing from an existing one only in case
            takes the existing spelling
            ``{"params": 建立參數的草稿, "suggested_tags": [{"tag", "existing"}]}``。建議的標籤去掉不合格與
            系統標籤；與既有標籤只差大小寫時改用既有的寫法

        Raises:
            LLMGenerationError: if the LLM response is malformed
                若 LLM 回傳格式不對
            LLMServiceError: if the LLM call fails (or a related error)
                若 LLM 呼叫失敗（或同類錯誤）
        """
        creator = self._creator(creator_name)
        try:
            # 既有標籤看的是它的 handler 負責的筆記類型（不是 PRODUCES）
            existing = [str(item["tag"]) for item in await self.tags(creator.HANDLER)]
        except AnkiConnectError as exc:
            # 既有標籤只是給 LLM 參考：Anki 連不上時照樣生成草稿（建卡時才真的需要 Anki）
            logger.warning("生成草稿時查不到既有標籤，改為不提供：%s", exc)
            existing = []
        try:
            context = await creator.draft_context(self.card_service, parameters)
        except AnkiConnectError as exc:
            # 情境（例如三語卡的牌組路徑）只是給 LLM 參考：Anki 連不上時照樣生成
            logger.warning("生成草稿時讀不到 %s 的情境，改為不提供：%s", creator_name, exc)
            context = {}
        draft = dict(await creator.execute_draft(parameters, existing[:MAX_PROMPT_TAGS], context))
        raw_tags = draft.pop("tags", None)
        return {"params": draft, "suggested_tags": _suggested_tags(raw_tags, existing)}

    async def read(self, handler_name: str, note_id: int) -> dict[str, object]:
        """Read a note through its handler (§4.3).

        handler 讀取（§4.3）。

        Handlers of card groups will later attach the whole group.

        成組卡片的 handler 之後會附上整組。

        Args:
            handler_name: the handler name
                handler 名稱
            note_id: the note ID
                筆記 ID

        Returns:
            the note detail from the handler
            handler 回傳的筆記內容

        Raises:
            HandlerNotFoundError: if the handler does not exist
                若 handler 不存在
            HandlerOperationUnsupportedError: if reading is not offered
                若不開放讀取
            NoteNotFoundError: if the note does not exist
                若筆記不存在
            NoteNotOwnedByHandlerError: if the note does not belong to this handler
                若筆記不歸這個 handler
        """
        handler = self.registry.get_handler(handler_name)
        _require(handler.CAPABILITIES.read)
        detail = await handler.execute_read(self.card_service, self.relation_service, note_id)
        # 讀取沒有副作用，讀完再檢查歸屬，省一次查詢
        _require_owned(handler, str(detail["note_type"]))
        return detail

    async def get(self, note_id: int) -> dict[str, object]:
        """Read any note generically, with its handler and permissions (§4.3, D4).

        通用讀取：任何筆記類型都能讀，附上負責的 handler 與權限（§4.3、D4）。

        Args:
            note_id: the note ID
                筆記 ID

        Returns:
            the note detail plus ``handler`` (``None`` if no handler owns the note type), ``permissions``,
            ``json_fields``, and ``toggles`` (the card-face switches, card_face_deep_links plan D4); without a handler
            every permission is denied with a reason and there are no switches
            筆記內容加上 ``handler``（沒有 handler 負責時為 ``None``）、``permissions``、``json_fields`` 與
            ``toggles``（卡面開關，card_face_deep_links 計畫書 D4）；沒有 handler 時每個權限都不允許並附原因，
            也沒有開關

        Raises:
            NoteNotFoundError: if the note does not exist
                若筆記不存在
        """
        note = await self.card_service.get_note(note_id)
        detail = note_detail(note)
        note_type = str(detail["note_type"])
        handler = self.registry.handler_for_note_type(note_type)
        if handler is None:
            reason = f"沒有 handler 負責 {note_type}"
            permissions = {
                name: {"allowed": False, "reason": reason} for name in ("update_fields", "update_json", "delete")
            }
            json_fields: dict[str, object] = {}
            toggles: list[dict[str, object]] = []
        else:
            caps = handler.CAPABILITIES
            permissions = {
                "update_fields": _permission(caps.update_fields),
                "update_json": _permission(caps.update_json),
                "delete": _permission(caps.delete),
            }
            values = note_field_values(note)
            # 所有 JSON 欄位都帶解析好的內容（口說卡的錄音、參考回答等，網頁列出來才能刪、加音檔）；
            # 能不能以表單編輯看 handler 的 JSON_FIELD_SPECS
            names = dict.fromkeys((*handler.JSON_FIELD_SPECS, *handler.JSON_FIELDS))
            json_fields = {
                name: json_field_state(values[name], handler, name) for name in names if name in values
            }
            toggles = handler.card_toggles(detail["tags"])  # type: ignore[arg-type]
        return {
            **detail,
            "handler": handler.handler_name if handler else None,
            "permissions": permissions,
            "json_fields": json_fields,
            "toggles": toggles,
        }

    async def update_fields(
        self, handler_name: str, note_id: int, fields: Mapping[str, object], *, sync: bool = True
    ) -> dict[str, object]:
        """Update fields (§4.4): write only the changed fields, and return the updated note with the sync warning.

        修改欄位（§4.4）：只寫有變的欄位，回傳修改後的完整筆記與同步提醒。

        When a media field is changed to an uploaded file name, the file is only committed to Anki here and is
        rolled back if the write fails (as in :meth:`create`). The replaced old file is not deleted: other notes may
        still use it.

        媒體欄位換成上傳的檔名時，檔案在這裡才存進 Anki，寫入失敗就撤回（同 ``create``）。換掉的舊檔案
        不刪：可能還有其他筆記在用。

        Args:
            handler_name: the handler name
                handler 名稱
            note_id: the note ID
                筆記 ID
            fields: the fields to change, keyed by field name
                要改的欄位，以欄位名稱為鍵

        Returns:
            the full updated note plus ``sync_warning``
            修改後的完整筆記，加上 ``sync_warning``

        Raises:
            FieldMismatchError: if a field does not belong to this note type
                若欄位不屬於這個筆記類型
            FieldNotEditableError: if a JSON field was changed
                若改了 JSON 欄位
            HandlerNotFoundError: if the handler does not exist
                若 handler 不存在
            HandlerOperationUnsupportedError: if updating is not offered
                若不開放修改
            MediaFieldInvalidError: if a media field does not hold an uploaded file name
                若媒體欄位填的不是上傳取得的檔名
            MediaUploadExpiredError: if an upload used is no longer in the staging area (nothing is written)
                若用到的上傳檔已不在暫存區（什麼都沒寫）
            NoteNotFoundError: if the note does not exist
                若筆記不存在
            NoteNotOwnedByHandlerError: if the note does not belong to this handler
                若筆記不歸這個 handler
        """
        handler = await self._owning_handler(handler_name, note_id, "update_fields")
        media = staged_names(fields, handler.MEDIA_FIELDS)
        async with committed_media(self.anki_client, self.staging, media):
            await handler.execute_update(
                self.card_service, self.relation_service, note_id, {"action": "update_fields", "fields": dict(fields)}
            )
        sync_warning = await self.sync_after_write() if sync else None
        detail = note_detail(await self.card_service.get_note(note_id))
        return {**detail, "sync_warning": sync_warning}

    async def update_json(
        self, handler_name: str, note_id: int, field_name: str, items: list[object], version: str
    ) -> dict[str, object]:
        """Write a whole JSON field (json_field_editor plan D4).

        整欄寫入一個 JSON 欄位（json_field_editor 計畫 D4）。

        Steps: check capability and ownership → version → format → write → the handler's follow-up → sync.

        步驟：檢查能力與歸屬 → 版本 → 格式 → 寫入 → handler 的善後 → 同步。

        Args:
            handler_name: the handler name
                handler 名稱
            note_id: the note ID
                筆記 ID
            field_name: the JSON field; must be in ``JSON_FIELD_SPECS``
                JSON 欄位，必須在 ``JSON_FIELD_SPECS`` 內
            items: the whole list
                整個清單
            version: the version obtained when reading (a hash of the field's raw string)
                讀取時拿到的版本（欄位原始字串的雜湊）

        Returns:
            ``{"items", "version", "error", "sync_warning"}``, the list and new version after writing
            ``{"items", "version", "error", "sync_warning"}``，寫入後的清單與新的版本

        Raises:
            FieldNotEditableError: if this field cannot be edited with a form
                若這個欄位不能以表單編輯
            HandlerNotFoundError: if the handler does not exist
                若 handler 不存在
            HandlerOperationUnsupportedError: if JSON editing is not offered
                若不開放 JSON 編輯
            JsonFieldConflictError: if the version does not match (changed elsewhere)
                若版本不符（別處改過）
            NoteNotFoundError: if the note does not exist
                若筆記不存在
            NoteNotOwnedByHandlerError: if the note does not belong to this handler
                若筆記不歸這個 handler
            pydantic.ValidationError: if an item is malformed (REST turns it into 422, with loc pointing at the item)
                若某一筆格式不對（REST 轉成 422，loc 指到第幾筆）
        """
        handler = await self._owning_handler(handler_name, note_id, "update_json")
        spec = handler.JSON_FIELD_SPECS.get(field_name)
        if spec is None:
            raise FieldNotEditableError(f"{field_name} 不能以表單編輯")
        raw = note_field_values(await self.card_service.get_note(note_id)).get(field_name, "")
        if json_field_version(raw) != version:
            raise JsonFieldConflictError(f"「{spec.title}」在別處被改過，請重新載入後再改")
        validated = TypeAdapter(list[spec.item]).validate_python(items)  # type: ignore[name-defined]
        data = [item.model_dump(mode="json") for item in validated]
        await AnkiJsonFieldManager.update_field(self.card_service, note_id, field_name, data)
        await handler.after_json_update(self.card_service, note_id, field_name, data)
        sync_warning = await self.sync_after_write()
        current = note_field_values(await self.card_service.get_note(note_id)).get(field_name, "")
        return {**json_field_state(current, handler, field_name), "sync_warning": sync_warning}

    def search_query(self, handler_name: str, conditions: list[tuple[str, str]]) -> str:
        """Turn web field-search conditions ("field button + keyword") into an Anki query; conditions are ANDed.

        網頁欄位搜尋：把「欄位按鈕＋關鍵字」的條件組成 Anki 查詢（條件之間是「且」）。

        - Limited to the note types this handler owns.
        - Each condition matches the Anki fields of its field button, and any one of them "containing" the keyword
          counts; key ``*`` means any field, and key ``#`` means a tag (having this tag or one of its child tags,
          without partial matching).
        - Keywords match literally (wildcards and the like are escaped); a keyword containing ``&``, ``<``, and so
          on also matches its HTML-escaped form (JSON fields and the Anki editor store escaped text). Blank keywords
          are skipped.

        - 限定這個 handler 負責的筆記類型。
        - 每個條件比對欄位按鈕對應的 Anki 欄位，任一個「包含」關鍵字就算；鍵 ``*`` 表示任何欄位，
          鍵 ``#`` 表示標籤（有這個標籤或它的子標籤，不做部分比對）。
        - 關鍵字照字面比對（萬用字元等會被跳脫）；含 ``&``、``<`` 等時也比對 HTML 轉義後的寫法
          （JSON 欄位與 Anki 編輯器存的是轉義後的文字）。空白的關鍵字略過。

        Args:
            handler_name: the handler name
                handler 名稱
            conditions: ``(field button key, keyword)`` pairs
                ``(欄位按鈕的鍵, 關鍵字)``

        Returns:
            the Anki query, handed to the card list search
            Anki 查詢，交給卡片清單的搜尋

        Raises:
            HandlerNotFoundError: if the handler does not exist
                若 handler 不存在
            HandlerOperationUnsupportedError: if field search is not offered
                若不開放欄位搜尋
            InvalidNoteFieldsError: if a field key cannot be searched
                若是不能搜尋的欄位鍵
        """
        handler = self.registry.get_handler(handler_name)
        _require(handler.CAPABILITIES.search)
        fields = {f.key: f.fields for f in handler.search_fields()}
        terms = [note_types_query(list(handler.supported_models))]
        for key, value in conditions:
            value = value.strip()
            if not value:
                continue
            if key == TAG_SEARCH_KEY:
                terms.append(tag_term(value))
                continue
            if key != ANY_FIELD_KEY and key not in fields:
                raise InvalidNoteFieldsError(f"「{handler.title}」不能搜尋這個欄位：{key}")
            targets: tuple[str | None, ...] = (None,) if key == ANY_FIELD_KEY else fields[key]
            variants = dict.fromkeys((value, html.escape(value)))
            alternatives = [contains_term(field, variant) for field in targets for variant in variants]
            terms.append(alternatives[0] if len(alternatives) == 1 else "(" + " OR ".join(alternatives) + ")")
        return " ".join(terms)

    async def run_action(
        self, note_id: int, action: str, params: Mapping[str, object], *, sync: bool = True
    ) -> str | None:
        """Run a named action (for example ``add_audio`` of speaking cards).

        執行具名動作（例如口說卡的 ``add_audio``）。

        The handler is found from the note type; no handler name is given.

        依筆記類型找 handler，不帶 handler 名稱。

        Args:
            note_id: the note ID
                筆記 ID
            action: the action name; must be in ``CAPABILITIES.actions``
                動作名稱，必須在 ``CAPABILITIES.actions`` 內
            params: the action parameters
                動作參數
            sync: whether to sync with AnkiWeb afterwards; a caller writing several things in a row passes
                ``False`` and calls :meth:`sync_after_write` once at the end
                寫完要不要同步 AnkiWeb；連續寫好幾筆的呼叫端傳 ``False``，最後自己呼叫一次 ``sync_after_write``

        Returns:
            the sync warning, or ``None`` if the sync succeeded or was not done
            同步提醒；同步成功或沒有同步時為 ``None``

        Raises:
            HandlerOperationUnsupportedError: if no handler owns the note, or the action is not offered
                若沒有 handler 負責，或動作不開放
            NoteNotFoundError: if the note does not exist
                若筆記不存在
        """
        note = await self.card_service.get_note(note_id)
        note_type = str(note["modelName"])
        handler = self.registry.handler_for_note_type(note_type)
        if handler is None:
            raise HandlerOperationUnsupportedError(f"沒有 handler 負責 {note_type}")
        _require_action(handler, action)
        await handler.execute_update(
            self.card_service, self.relation_service, note_id, {**params, "action": action}
        )
        return await self.sync_after_write() if sync else None

    def check_action(self, note_type: str, action: str, params: Mapping[str, object]) -> None:
        """Check, without writing, that a note type offers an action and the parameters fit its model.

        不寫入，只檢查這種筆記類型開放這個動作、參數也符合它的模型。

        TG uses it to refuse a malformed card link before showing anything (for example a delete link for a field
        that cannot be deleted from).

        TG 用它在顯示任何東西之前擋下格式不對的卡面連結（例如刪除連結指到不能刪的欄位）。

        Args:
            note_type: the note type
                筆記類型
            action: the action name
                動作名稱
            params: the action parameters (without ``action``)
                動作參數（不含 ``action``）

        Raises:
            HandlerOperationUnsupportedError: if no handler owns the note type, or the action is not offered
                若沒有 handler 負責，或動作不開放
            InvalidNoteFieldsError: if the parameters do not fit the action's model
                若參數不符動作的模型
        """
        handler = self.registry.handler_for_note_type(note_type)
        if handler is None:
            raise HandlerOperationUnsupportedError(f"沒有 handler 負責 {note_type}")
        _require_action(handler, action)
        handler.parse_action({**params, "action": action})

    async def validate_note_action(
        self, handler_name: str, note_id: int, action: str, params: Mapping[str, object]
    ) -> None:
        """Check a web action before anything is written: offered to the web, the note is its own, parameters fit.

        寫入任何東西之前檢查網頁的動作：開放給網頁、筆記歸這個 handler、參數符合。

        The order matters: a note that does not exist or belongs to another handler is reported as such (404, 400)
        whatever the body holds; only then are the parameters checked against the action's model and the
        parameters the web must send (``WEB_REQUIRED_PARAMS``). Kept apart from :meth:`run_note_action` so the REST
        layer turns exactly the parameter check into a 422 with field locations; a ``ValidationError`` raised later
        (for example from parsing Anki's reply after writing) must not be reported as "your parameters are wrong".

        順序有意義：筆記不存在或不歸這個 handler 時，不論 body 是什麼都照實回報（404、400）；之後才以動作的模型與
        網頁必送的參數（``WEB_REQUIRED_PARAMS``）檢查參數。和 ``run_note_action`` 分開，REST 層只把參數檢查轉成帶欄位
        位置的 422；之後才拋的 ``ValidationError``（例如寫入後解析 Anki 的回應）不能被說成「參數錯了」。

        Args:
            handler_name: the handler name
                handler 名稱
            note_id: the note ID
                筆記 ID
            action: the action name
                動作名稱
            params: the action parameters (without ``action``)
                動作參數（不含 ``action``）

        Raises:
            HandlerNotFoundError: if the handler does not exist
                若 handler 不存在
            HandlerOperationUnsupportedError: if the action is not offered, or only to internal callers such as TG
                (``INTERNAL_ACTIONS``)
                若動作不開放，或只給 TG 等內部呼叫端（``INTERNAL_ACTIONS``）
            NoteNotFoundError: if the note does not exist
                若筆記不存在
            NoteNotOwnedByHandlerError: if the note does not belong to this handler
                若筆記不歸這個 handler
            pydantic.ValidationError: if the parameters fail the action's model, or a parameter the web must send is
                missing
                若參數不符動作的模型，或少了網頁必送的參數
        """
        handler = self.registry.get_handler(handler_name)
        _require_web_action(handler, action)
        note = await self.card_service.get_note(note_id)
        _require_owned(handler, str(note["modelName"]))
        parameters = {**params, "action": action}
        handler.ACTION_PARAMS[action].model_validate(parameters)
        missing = [name for name in handler.WEB_REQUIRED_PARAMS.get(action, ()) if parameters.get(name) is None]
        if missing:
            raise ValidationError.from_exception_data(
                handler.ACTION_PARAMS[action].__name__,
                [{"type": "missing", "loc": (name,), "input": dict(params)} for name in missing],
            )

    async def run_note_action(
        self, handler_name: str, note_id: int, action: str, params: Mapping[str, object]
    ) -> dict[str, object]:
        """Run a named action from the web (card_face_deep_links plan D3), returning the note after the change.

        網頁執行具名動作（card_face_deep_links 計畫書 D3），回傳修改後的筆記。

        Steps: the handler exists and offers the action to the web → the note is its own → each media parameter
        (``ACTION_MEDIA``) holds an upload of its kind, a built-in avatar where allowed, or blank → the uploads are
        stored in Anki and the action runs; if it fails they are taken back out and the staged files stay, so the same
        request can simply be sent again (a built-in avatar copied by the action stays: it is the same file every
        time) → sync. The parameters themselves are checked by the action (``BaseHandler.parse_action``); the REST
        layer checks them first with :meth:`validate_note_action` to answer 422 with field locations. TG runs the
        same handler action through :meth:`run_action`.

        步驟：handler 存在且對網頁開放這個動作 → 筆記歸它 → 每個媒體參數（``ACTION_MEDIA``）是那個種類的上傳、允許的地方
        是內建頭像，或空白 → 上傳存進 Anki，執行動作；失敗就撤回，暫存檔留著，可以直接重送（動作複製進去的內建頭像
        留著：每次都是同一個檔案）→ 同步。參數本身由動作檢查（``BaseHandler.parse_action``）；REST 層先以
        ``validate_note_action`` 驗證，才能回帶欄位位置的 422。TG 經 ``run_action`` 執行同一個 handler 動作。

        Args:
            handler_name: the handler name
                handler 名稱
            note_id: the note ID
                筆記 ID
            action: the action name; must be in ``CAPABILITIES.actions``
                動作名稱，必須在 ``CAPABILITIES.actions`` 內
            params: the action parameters (without ``action``)
                動作參數（不含 ``action``）

        Returns:
            the note after the change, as returned by :meth:`get`, plus ``sync_warning``
            修改後的筆記（同 ``get``），加上 ``sync_warning``

        Raises:
            AnkiConnectError: if AnkiConnect fails (the uploads are taken back out)
                若 AnkiConnect 失敗（上傳檔會撤回）
            FluencyTidesError: whatever the action itself refuses, for example ``InvalidNoteFieldsError`` for bad
                parameters or ``JsonItemChangedError`` when the entry is gone (the uploads are taken back out)
                動作本身拒絕的錯誤，例如參數不對的 ``InvalidNoteFieldsError``、那一筆不在了的
                ``JsonItemChangedError``（上傳檔會撤回）
            HandlerNotFoundError: if the handler does not exist
                若 handler 不存在
            HandlerOperationUnsupportedError: if the action is not offered, or only to internal callers (nothing is
                written)
                若動作不開放，或只給內部呼叫端（什麼都沒寫）
            MediaFieldInvalidError: if a media parameter is not an upload of its kind, an allowed built-in avatar, or
                blank (nothing is written)
                若媒體參數不是那個種類的上傳、允許的內建頭像或空白（什麼都沒寫）
            MediaUploadExpiredError: if an upload used is no longer in the staging area (nothing is written)
                若用到的上傳檔已不在暫存區（什麼都沒寫）
            NoteNotFoundError: if the note does not exist
                若筆記不存在
            NoteNotOwnedByHandlerError: if the note does not belong to this handler
                若筆記不歸這個 handler
        """
        handler = self.registry.get_handler(handler_name)
        _require_web_action(handler, action)
        note = await self.card_service.get_note(note_id)
        _require_owned(handler, str(note["modelName"]))
        parameters = {**params, "action": action}
        media = handler.ACTION_MEDIA.get(action, {})
        _check_web_media(parameters, media)
        async with committed_media(self.anki_client, self.staging, staged_names(parameters, media)):
            await handler.execute_update(self.card_service, self.relation_service, note_id, parameters)
        sync_warning = await self.sync_after_write()
        return {**await self.get(note_id), "sync_warning": sync_warning}

    # =========================================================================
    # AI 語音（tts_voicepeak 計畫書 §4.6）
    # =========================================================================

    async def _tts_source(self, handler_name: str, note_id: int, field_name: str, index: str) -> TTSSource:
        """Check that the note is the handler's and its audio can be saved from the web, then read the position.

        檢查筆記歸這個 handler、網頁可以存它的音檔，再讀出這個位置要念的內容。
        """
        handler = self.registry.get_handler(handler_name)
        _require_web_action(handler, "add_audio")
        note = await self.card_service.get_note(note_id)
        _require_owned(handler, str(note["modelName"]))
        fields = note.get("fields")
        if not isinstance(fields, dict):
            logger.error("AI 語音：筆記 %s 的欄位格式不對（%s），無法讀出要念的文字", note_id, type(fields).__name__)
            raise AnkiFieldCorruptedError(f"筆記 {note_id} 的欄位格式不對，無法讀出要念的文字。")
        return tts_service.source_for(handler, field_name, index, fields, note_type=str(note["modelName"]))

    async def tts_choice(self, handler_name: str, note_id: int, field_name: str, index: str) -> dict[str, object]:
        """Return what a card position reads aloud and the voices that can read it, default first.

        回傳卡片某個位置要念的文字，以及能念的角色（預設角色排第一）。

        Args:
            handler_name: the handler name
                handler 名稱
            note_id: the note ID
                筆記 ID
            field_name: the field the audio goes into, as on the card's link
                音檔要寫進的欄位，和卡面連結上的一樣
            index: the slot index from the link
                連結上的位置

        Returns:
            ``{"text", "sentences", "language", "voices": [{"id", "name", "avatar", "starred", "style"}],
            "default_voice"}``; ``style`` is ``{"kind", "controls"}`` or ``None`` (see ``tts_service.style_info``)
            ``{"text", "sentences", "language", "voices": [{"id", "name", "avatar", "starred", "style"}],
            "default_voice"}``；``style`` 是 ``{"kind", "controls"}`` 或 ``None``（見 ``tts_service.style_info``）

        Raises:
            HandlerNotFoundError: if there is no such handler
                若沒有這個 handler
            HandlerOperationUnsupportedError: if the handler does not offer ``add_audio`` to the web
                若 handler 沒有對網頁開放 ``add_audio``
            NoteNotFoundError: if the note does not exist
                若筆記不存在
            NoteNotOwnedByHandlerError: if the note does not belong to this handler
                若筆記不歸這個 handler
            AnkiFieldCorruptedError: if a field cannot be read
                若欄位讀不出來
            JsonItemChangedError: if the position points at an answer that does not exist
                若位置指到不存在的回答
            TTSError: if the position cannot be read aloud, or the engines cannot list their voices (see
                ``tts_service``)
                若這個位置無法朗讀，或引擎取不到角色清單（見 ``tts_service``）
        """
        source = await self._tts_source(handler_name, note_id, field_name, index)
        choice = await tts_service.voice_choice(source)
        return {
            "text": source.text,
            "sentences": split_sentences(source.text),
            "language": source.language,
            "voices": [
                {
                    "id": voice.full_id,
                    "name": voice.name,
                    "avatar": tts_service.avatar_for(voice),
                    "starred": voice.full_id in choice.starred,
                    "style": await tts_service.style_info(voice),
                }
                for voice in choice.voices
            ],
            "default_voice": choice.default_voice,
        }

    async def tts_style(
        self, handler_name: str, note_id: int, field_name: str, index: str, voice: str
    ) -> dict[str, object]:
        """Ask the LLM how one voice should read a card position, sentence by sentence.

        請 LLM 推薦某個角色逐句怎麼念卡片的某個位置。

        Nothing is synthesized or written; the web shows the style for the user to adjust, then sends it with
        :meth:`tts_synthesize`.

        不合成也不寫入；網頁把念法顯示給使用者調整，再隨 ``tts_synthesize`` 送出。

        Args:
            handler_name: the handler name
                handler 名稱
            note_id: the note ID
                筆記 ID
            field_name: the field the audio goes into
                音檔要寫進的欄位
            index: the slot index from the link
                連結上的位置
            voice: the full voice ID
                完整的角色 ID

        Returns:
            ``{"style", "reason"}``: the style as the engine's JSON (with ``kind``) and the LLM's reason
            ``{"style", "reason"}``：念法（引擎的 JSON，帶 ``kind``）與 LLM 的理由

        Raises:
            HandlerNotFoundError: if there is no such handler
                若沒有這個 handler
            HandlerOperationUnsupportedError: if the handler does not offer ``add_audio`` to the web
                若 handler 沒有對網頁開放 ``add_audio``
            NoteNotFoundError: if the note does not exist
                若筆記不存在
            NoteNotOwnedByHandlerError: if the note does not belong to this handler
                若筆記不歸這個 handler
            AnkiFieldCorruptedError: if a field cannot be read
                若欄位讀不出來
            JsonItemChangedError: if the position points at an answer that does not exist
                若位置指到不存在的回答
            LLMGenerationError: if the LLM's answer has the wrong shape
                若 LLM 的回答格式不對
            LLMServiceError: if the LLM call fails (or a related error)
                若 LLM 呼叫失敗（或同類錯誤）
            TemplateEngineError: if a prompt template is broken
                若提示詞模板有誤
            TTSError: if the position cannot be read, or the voice has no reading styles (see ``tts_service``)
                若這個位置無法朗讀，或角色沒有念法（見 ``tts_service``）
        """
        source = await self._tts_source(handler_name, note_id, field_name, index)
        recommended = await tts_service.recommend_style(source, field_name, voice)
        return {"style": recommended.style.to_json(), "reason": recommended.reason}

    async def tts_synthesize(
        self,
        handler_name: str,
        note_id: int,
        field_name: str,
        index: str,
        voice: str,
        style: Mapping[str, Any] | None = None,
    ) -> dict[str, object]:
        """Synthesize a card position with one voice and put the mp3 in the staging area.

        用一個角色合成卡片某個位置，把 mp3 放進暫存區。

        Nothing is written to Anki; the web saves the clip with ``add_audio``.

        不寫進 Anki；網頁再用 ``add_audio`` 存進卡片。

        Args:
            handler_name: the handler name
                handler 名稱
            note_id: the note ID
                筆記 ID
            field_name: the field the audio goes into
                音檔要寫進的欄位
            index: the slot index from the link
                連結上的位置
            voice: the full voice ID
                完整的角色 ID
            style: the reading style sent by the web (checked by the engine); ``None`` reads with the defaults
                網頁送來的念法（由引擎檢查）；``None`` 用預設的念法

        Returns:
            ``{"filename", "kind", "size", "speaker", "avatar"}``
            ``{"filename", "kind", "size", "speaker", "avatar"}``

        Raises:
            HandlerNotFoundError: if there is no such handler
                若沒有這個 handler
            HandlerOperationUnsupportedError: if the handler does not offer ``add_audio`` to the web
                若 handler 沒有對網頁開放 ``add_audio``
            MediaConvertFailedError: if converting to mp3 fails
                若轉 mp3 失敗
            MediaConverterUnavailableError: if the backend cannot find or start ffmpeg
                若後端找不到或無法啟動 ffmpeg
            NoteNotFoundError: if the note does not exist
                若筆記不存在
            NoteNotOwnedByHandlerError: if the note does not belong to this handler
                若筆記不歸這個 handler
            AnkiFieldCorruptedError: if a field cannot be read
                若欄位讀不出來
            JsonItemChangedError: if the position points at an answer that does not exist
                若位置指到不存在的回答
            MediaTooLargeError: if the mp3 exceeds the audio size limit
                若 mp3 超過音檔的大小上限
            OSError: if the staging directory cannot be written
                若暫存目錄寫不進去
            TTSError: if the position cannot be read or the synthesis fails
                若這個位置無法朗讀或合成失敗
        """
        source = await self._tts_source(handler_name, note_id, field_name, index)
        clip = await tts_service.synthesize(source, voice, style=style, media=MediaService(staging=self.staging))
        return {"filename": clip.filename, "kind": "audio", "size": clip.size, "speaker": clip.speaker, "avatar": clip.avatar}

    async def delete(self, handler_name: str, note_id: int) -> str | None:
        """Delete a note (§4.5); when deleting is not offered, neither Anki nor relations are touched.

        刪除（§4.5）：不開放時 Anki 與關聯都不會被動到。

        Args:
            handler_name: the handler name
                handler 名稱
            note_id: the note ID
                筆記 ID

        Returns:
            the sync warning, or ``None`` if the sync succeeded
            同步提醒；同步成功時為 ``None``

        Raises:
            HandlerNotFoundError: if the handler does not exist
                若 handler 不存在
            HandlerOperationUnsupportedError: if deleting is not offered
                若不開放刪除
            NoteNotFoundError: if the note does not exist
                若筆記不存在
            NoteNotOwnedByHandlerError: if the note does not belong to this handler
                若筆記不歸這個 handler
        """
        handler = await self._owning_handler(handler_name, note_id, "delete")
        await handler.execute_delete(self.card_service, self.relation_service, note_id)
        return await self.sync_after_write()

    async def graph(
        self,
        handler_name: str,
        deck: str | None = None,
        *,
        note_type: str | None = None,
        label_field: str | None = None,
        depth: int = 1,
    ) -> dict[str, object]:
        """Read a handler's graph (§4.6).

        讀取 handler 的圖譜（§4.6）。

        Args:
            handler_name: the handler name
                handler 名稱
            deck: the deck to limit to; ``None`` means no limit
                要限定的牌組；``None`` 表示不限定
            note_type: the note type to limit to; ``None`` means no limit
                要限定的筆記類型；``None`` 表示不限定
            label_field: the field used as node labels; ``None`` uses the handler's default
                作為節點標籤的欄位；``None`` 時用 handler 的預設
            depth: how many levels a tree graph expands, ``0`` meaning all; other graphs ignore it
                樹狀圖譜展開的層數，``0`` 表示全部；其他圖譜不使用

        Returns:
            the graph from the handler
            handler 回傳的圖譜

        Raises:
            HandlerNotFoundError: if the handler does not exist
                若 handler 不存在
            HandlerOperationUnsupportedError: if the graph is not offered
                若不開放圖譜
            InvalidNoteQueryError: if a parameter does not apply
                若參數不適用
        """
        handler = self.registry.get_handler(handler_name)
        graph = handler.CAPABILITIES.graph
        if not graph.supported:
            raise HandlerOperationUnsupportedError(graph.reason or "")
        return await handler.execute_read_graph(
            self.card_service, self.relation_service, deck, note_type=note_type, label_field=label_field, depth=depth
        )

    async def _owning_handler(self, handler_name: str, note_id: int, operation: str) -> BaseHandler:
        """Run the pre-write checks: the handler exists, offers the operation, and the note exists and is its own.

        寫入前的檢查：handler 存在、操作開放、筆記存在且歸它。
        """
        handler = self.registry.get_handler(handler_name)
        _require(getattr(handler.CAPABILITIES, operation))
        note = await self.card_service.get_note(note_id)
        _require_owned(handler, str(note["modelName"]))
        return handler

    # =========================================================================
    # 寫入後同步
    # =========================================================================

    async def sync_after_write(self) -> str | None:
        """Force a sync after writing and wait for it to finish; return a warning instead of raising on failure (D1).

        寫入後強制同步並等它完成；失敗時回傳提醒文字而不是拋錯（D1）。

        Returns:
            the warning (plain text; TG adds its own line breaks), or ``None`` if the sync succeeded
            提醒文字（純文字，TG 自己加換行）；同步成功時為 ``None``
        """
        return await sync_warning(self.anki_client)


async def sync_warning(anki_client: AnkiClient) -> str | None:
    """Force a sync with AnkiWeb and return a user-facing warning on failure.

    強制同步 AnkiWeb；失敗時回傳給使用者看的提醒。

    On failure the data is already written to desktop Anki, just not synced. Write points that do not yet go
    through the service layer (TG's ``_sync_with_warning``) share the same warning text.

    失敗時資料已寫進電腦版 Anki，只是沒同步。給還沒經過服務層的寫入點（TG 的 ``_sync_with_warning``）共用同一份
    提醒文字。

    Args:
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端

    Returns:
        the warning, or ``None`` if the sync succeeded. When someone has to act in desktop Anki (a full sync is
        needed, or AnkiWeb is not logged in) the warning carries the client's own advice, because retrying will
        not fix it; any other failure gets the generic "will retry" warning.
        提醒文字；同步成功時為 ``None``。要有人到電腦版 Anki 處理時（需要全量同步、沒有登入 AnkiWeb），提醒帶上
        客戶端給的處理說明，因為再試也不會好；其他失敗是一般的「下次會再試」。

        The warning is plain text with no HTML special characters: TG appends it to an HTML reply without
        escaping (``sync_suffix``). That holds because the client replaces the message with its own fixed advice
        whenever ``sync_issue`` is set; AnkiConnect's original text never reaches the warning.
        提醒是不含 HTML 特殊字元的純文字：TG 不轉義就把它接在 HTML 回覆後面（``sync_suffix``）。這一點成立，是因為
        ``sync_issue`` 有值時客戶端已經把訊息換成它自己固定的說明；AnkiConnect 原本的文字不會進到提醒裡。
    """
    try:
        await anki_client.sync(raise_errors=True, force=True)
    except AnkiConnectError as exc:
        # The client has logged the failure itself; this line records what the user was told and why.
        # 客戶端自己記過這次失敗；這一行記的是回給使用者什麼、依據是什麼。
        logger.warning("寫入後同步失敗（sync_issue=%s），回提醒給使用者: %s", exc.sync_issue, exc)
        # Read the client's verdict (sync_issue), not the message text. When it is set someone has to act in
        # desktop Anki, so retrying will not help, and the client's message already says what to do (see
        # ``AnkiConnectError`` in the client module).
        # 看客戶端的判定（sync_issue），不比對訊息文字。有值表示要有人到電腦版 Anki 處理，再試也不會好；該怎麼做
        # 客戶端的訊息已經寫了（見客戶端模組的 ``AnkiConnectError``）。
        if exc.sync_issue is not None:
            return f"⚠️ 已寫入 Anki，但沒有同步到 AnkiWeb：{exc.message}"
        return "⚠️ 已寫入 Anki，但同步 AnkiWeb 失敗；下次操作會再試。"
    except Exception:  # noqa: BLE001 - 資料已經寫入：同步出任何錯都只能是提醒，不能讓呼叫端以為寫入失敗
        # The client lets errors that are not AnkiConnectError through (a reply it cannot parse, for example). The
        # write has already succeeded, so reporting a failure here would make the user create the card again.
        # 客戶端會放行不是 AnkiConnectError 的錯誤（例如解讀不了的回應）。寫入已經成功，這裡回報失敗的話使用者會
        # 再建一次卡。
        logger.exception("寫入後同步發生未預期的錯誤，回一般的提醒給使用者")
        return "⚠️ 已寫入 Anki，但同步 AnkiWeb 失敗；下次操作會再試。"
    return None


@cache
def standard_params_model(
    note_type: str,
    field_names: tuple[str, ...],
    locked: frozenset[str],
    media: tuple[tuple[str, str], ...] = (),
) -> type[BaseModel]:
    """Build the standard create parameter model (D3): every field is an optional string, the first one required.

    標準建立的參數模型（D3）：每個欄位都是選填字串，第一個欄位必填。

    JSON fields are left out; media fields are listed and marked with ``x-ui`` (``audio``, ``image``) in the schema,
    so the web page shows an upload widget and submits the file name returned by ``POST /media`` (media_upload plan
    D3). Extra keys are not rejected here; the handler (``FIELD_NOT_EDITABLE``) and ``CardService``
    (``FIELD_MISMATCH``) report them. Field names may contain spaces and other characters, so they map through
    aliases. The result is cached per argument set.

    JSON 欄位不列；媒體欄位照列，並在 schema 標上 ``x-ui``（``audio``、``image``），網頁顯示上傳元件、
    送出 ``POST /media`` 回傳的檔名（media_upload 計畫書 D3）。多餘的鍵不在這裡擋，交給 handler
    （``FIELD_NOT_EDITABLE``）與 ``CardService``（``FIELD_MISMATCH``）回報。欄位名可能含空白等字元，
    所以以別名對應。結果依參數組合快取。

    Args:
        note_type: the note type (used to name the model)
            筆記類型（模型名稱用）
        field_names: Anki's field names, in order
            Anki 的欄位名，依順序
        locked: the JSON fields
            JSON 欄位
        media: ``(media field, kind)`` pairs; a tuple rather than a dict so it can be cached
            ``(媒體欄位, 種類)``；為了能快取，用 tuple 而不是 dict

    Returns:
        the Pydantic model
        Pydantic 模型
    """
    kinds = dict(media)
    definitions: dict[str, object] = {}
    for index, name in enumerate(field_names):
        if name in locked:
            continue
        if index == 0:
            # Anki 不允許第一個欄位為空，也以它判斷重複
            first = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
            definitions[f"field_{index}"] = (first, Field(alias=name, title=name))
        elif name in kinds:
            extra = {"x-ui": kinds[name]}
            definitions[f"field_{index}"] = (str, Field(default="", alias=name, title=name, json_schema_extra=extra))
        else:
            definitions[f"field_{index}"] = (str, Field(default="", alias=name, title=name))
    return create_model(  # type: ignore[call-overload]
        f"Create_{note_type}",
        __config__=ConfigDict(extra="allow"),
        **definitions,
    )


def json_field_version(raw: str) -> str:
    """Return the version of a JSON field: the first 16 hex digits of the raw string's SHA-256.

    回傳 JSON 欄位的版本：原始字串的 SHA-256 前 16 碼。

    See json_field_editor plan D3.

    見 json_field_editor 計畫 D3。

    Args:
        raw: the field's raw string
            欄位的原始字串

    Returns:
        the version
        版本
    """
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def json_field_state(raw: str, handler: BaseHandler | None = None, field_name: str = "") -> dict[str, object]:
    """Return one JSON field as returned by a read: the parsed list, the version, the error, and the segments.

    回傳讀取時的一個 JSON 欄位：解析好的清單、版本、錯誤與分段。

    Each item also has its fingerprint (``item_fingerprint``, the same as the person card template's), so the web page
    can find the item a card link points at without a third copy of the algorithm (card_face_deep_links plan D5).
    Every JSON field gets fingerprints, but the keys hashed are the person card's: on other cards (speaking cards'
    recordings, references) they do not tell items apart and must not be used to find one; deleting there sends the
    entry itself (``expected``). Fingerprints can repeat, so they are used together with the index
    (``resolve_index``).

    每一筆另附指紋（``item_fingerprint``，和人脈卡模板的相同），網頁找卡面連結指的那一筆時不必再寫第三份演算法
    （card_face_deep_links 計畫書 D5）。所有 JSON 欄位都附指紋，但算的是人脈卡的鍵：其他卡片（口說卡的錄音、
    參考範本）的指紋分不出哪一筆，不能拿來找同一筆；那邊刪除時送回整筆（``expected``）。指紋可能重複，
    要和序號一起用（``resolve_index``）。

    ``segments`` is each item's card-face segment for a list the handler declares ``segmented``
    (``BaseHandler.item_segments``, person_list_reorder plan D3), so the web needs no copy of the rules.

    ``segments`` 是 handler 宣告為 ``segmented`` 的清單每一筆在卡面上屬於哪一段（``BaseHandler.item_segments``，
    person_list_reorder 計畫書 D3），網頁不必再寫一份規則。

    Args:
        raw: the field's raw string
            欄位的原始字串
        handler: the owning handler, for the segments; ``None`` leaves them out
            負責的 handler（算分段用）；``None`` 時不算
        field_name: the field name, for the segments
            欄位名稱（算分段用）

    Returns:
        ``{"items", "fingerprints", "version", "error", "segments"}``; ``fingerprints`` (and ``segments`` when it
        is a list) match ``items`` one to one. When the field is corrupted, ``items`` and ``fingerprints`` are empty,
        ``segments`` is ``None``, and ``error`` holds the message (it cannot be edited); otherwise ``error`` is
        ``None``. ``segments`` is ``None`` for a list that is not segmented or when no handler is given
        ``{"items", "fingerprints", "version", "error", "segments"}``；``fingerprints``（以及是清單時的
        ``segments``）和 ``items`` 一一對應。壞掉時 ``items`` 與 ``fingerprints`` 都是空的、``segments`` 為
        ``None``、``error`` 為訊息（不能編輯）；否則 ``error`` 為 ``None``。不分段的清單、沒給 handler 時
        ``segments`` 為 ``None``
    """
    try:
        items: list[object] = AnkiJsonFieldManager.parse_field_string(raw)
        error = None
    except AnkiFieldCorruptedError as exc:
        items, error = [], exc.message
    return {
        "items": items,
        "fingerprints": [item_fingerprint(item) for item in items],
        "version": json_field_version(raw),
        "error": error,
        "segments": handler.item_segments(field_name, items) if handler is not None and error is None else None,
    }


def json_field_specs(handler: BaseHandler) -> dict[str, object]:
    """Return the JSON field formats for ``GET /handlers``: the title, each item's JSON Schema, and the ordering.

    回傳 ``GET /handlers`` 的 JSON 欄位格式：標題、每一筆的 JSON Schema 與排序方式。

    Args:
        handler: the handler
            handler

    Returns:
        ``{field name: {"title", "item_schema", "reorder", "segments", "time_keys"}}``
        ``{欄位名稱: {"title", "item_schema", "reorder", "segments", "time_keys"}}``
    """
    return {
        name: {
            "title": spec.title,
            "item_schema": spec.item.model_json_schema(),
            "reorder": spec.reorder,
            "segments": list(spec.segments),
            "time_keys": list(spec.time_keys),
        }
        for name, spec in handler.JSON_FIELD_SPECS.items()
    }


def web_action_schemas(handler: BaseHandler) -> dict[str, object]:
    """Return the JSON Schema of each named action the web may call, for ``GET /handlers``.

    回傳網頁能呼叫的每個具名動作的 JSON Schema（``GET /handlers`` 用）。

    The ``action`` key is left out (it is in the URL), and so are the actions only internal callers may use
    (``INTERNAL_ACTIONS``); ``WEB_REQUIRED_PARAMS`` are added to ``required`` (so the web sees ``delete_entry``'s
    ``expected`` as required). The web reads choices such as which fields ``delete_entry`` accepts from here instead
    of keeping its own copy.

    不含 ``action`` 鍵（在網址上），也不含只給內部呼叫端的動作（``INTERNAL_ACTIONS``）；``WEB_REQUIRED_PARAMS``
    會加進 ``required``（網頁因此看到 ``delete_entry`` 的 ``expected`` 是必填）。網頁從這裡讀 ``delete_entry``
    能刪哪些欄位之類的選項，不必自己再寫一份。

    Args:
        handler: the handler
            handler

    Returns:
        ``{action: JSON Schema}``
        ``{動作: JSON Schema}``
    """
    schemas: dict[str, object] = {}
    for action, model in handler.ACTION_PARAMS.items():
        if action in handler.INTERNAL_ACTIONS:
            continue
        schema = model.model_json_schema()
        schema.get("properties", {}).pop("action", None)
        required = [name for name in schema.get("required", []) if name != "action"]
        schema["required"] = required
        for name in handler.WEB_REQUIRED_PARAMS.get(action, ()):
            if name not in required:
                required.append(name)
        schemas[action] = schema
    return schemas


def _suggested_tags(raw: object, existing: list[str]) -> list[dict[str, object]]:
    """Clean up the LLM's suggested tags and mark which already exist.

    整理 LLM 建議的標籤。

    Invalid ones (containing whitespace, system tags, and so on) are dropped and duplicates removed; a tag
    differing from an existing one only in case takes the existing spelling.

    不合格（含空白、系統標籤等）的丟掉、去重；與既有標籤只差大小寫時用既有的寫法。
    """
    known = {tag.casefold(): tag for tag in existing}
    result: list[dict[str, object]] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        try:
            cleaned = normalize_tags([str(item)])
        except TagInvalidError:
            continue
        if not cleaned or cleaned[0].casefold() in seen:
            continue
        tag = known.get(cleaned[0].casefold(), cleaned[0])
        seen.add(tag.casefold())
        result.append({"tag": tag, "existing": tag.casefold() in known})
    return result


def _create_media_fields(creator: BaseCreator) -> list[str]:
    """Return the create parameters that hold media.

    回傳建卡參數裡的媒體欄位。

    For standard creation these are the handler's ``MEDIA_FIELDS``; for creators declaring ``CREATE_PARAMS`` they
    are the parameters whose schema is marked ``x-ui: audio`` / ``image`` (the creator checks them and builds the
    fields itself; this only commits the files to Anki).

    標準建立就是 handler 的 ``MEDIA_FIELDS``；宣告 ``CREATE_PARAMS`` 的 creator 是 schema 標了
    ``x-ui: audio``／``image`` 的參數（creator 自己檢查、組欄位，這裡只負責把檔案存進 Anki）。
    """
    if creator.CREATE_PARAMS is None:
        return list(creator.handler.MEDIA_FIELDS)
    properties = creator.CREATE_PARAMS.model_json_schema().get("properties", {})
    return [name for name, prop in properties.items() if isinstance(prop, dict) and prop.get("x-ui") in MEDIA_KINDS]


def _draft_schema(creator: BaseCreator) -> dict[str, object] | None:
    """Return the draft form of the web preview flow (the JSON Schema of ``DRAFT_PARAMS``).

    回傳網頁預覽流程的草稿表單（``DRAFT_PARAMS`` 的 JSON Schema）。

    Returns ``None`` when the creator has no such flow.

    沒有這個流程時為 ``None``。
    """
    create = creator.CAPABILITIES.create
    if creator.DRAFT_PARAMS is None or not create.supported or create.flow != "preview" or "web" not in create.channels:
        return None
    return creator.DRAFT_PARAMS.model_json_schema()


def _require(operation: Operation) -> None:
    """Raise when the operation is not offered, with the capability's declared reason as the message.

    操作不開放時拋錯，訊息為能力宣告的原因。
    """
    if not operation.supported:
        raise HandlerOperationUnsupportedError(operation.reason or "")


def _check_web_media(parameters: Mapping[str, object], media: Mapping[str, str]) -> None:
    """Check the media parameters of a web action: each holds an upload of its kind, an allowed avatar, or blank.

    檢查網頁動作的媒體參數：每個都是那個種類的上傳、允許的頭像，或空白。

    The web always uploads first (``POST /media``), so any other name would make the card point at a file that may
    not be in Anki, or at audio where an image belongs.

    網頁一律先上傳（``POST /media``）；其他名稱會讓卡片指到 Anki 裡可能沒有的檔案，或在該放圖片的地方放了音檔。

    Args:
        parameters: the action parameters
            動作參數
        media: media parameter → what it takes (``ActionMediaKind``)
            媒體參數 → 能填什麼（``ActionMediaKind``）

    Raises:
        MediaFieldInvalidError: if a parameter holds anything else
            若參數填了其他東西
    """
    for name, kind in media.items():
        value = parameters.get(name)
        text = value.strip() if isinstance(value, str) else ""
        if not text:
            continue
        uploaded = uploaded_media_kind(text)
        if uploaded == ("image" if kind == "avatar" else kind):
            continue
        if kind == "avatar" and text in avatar_service.web_avatars():
            continue
        expected = {"audio": "音檔", "image": "圖片", "avatar": "圖片或內建頭像"}[kind]
        raise MediaFieldInvalidError(f"{name} 要填上傳的{expected}（POST /media{'、GET /avatars' if kind == 'avatar' else ''}）：{text}")


def _require_action(handler: BaseHandler, action: str) -> None:
    """Raise unless the handler offers this named action.

    handler 沒有開放這個具名動作時拋錯。
    """
    if action not in handler.CAPABILITIES.actions:
        raise HandlerOperationUnsupportedError(f"「{handler.title}」不支援動作：{action}")


def _require_web_action(handler: BaseHandler, action: str) -> None:
    """Raise unless the handler offers this named action to the web (offered and not in ``INTERNAL_ACTIONS``).

    handler 沒有對網頁開放這個具名動作時拋錯（要開放，而且不在 ``INTERNAL_ACTIONS``）。
    """
    _require_action(handler, action)
    if action in handler.INTERNAL_ACTIONS:
        raise HandlerOperationUnsupportedError(f"「{handler.title}」的 {action} 只給 TG 使用，網頁不能呼叫")


def _require_owned(handler: BaseHandler, note_type: str) -> None:
    """Raise unless the note type belongs to the handler (D1).

    筆記的類型要歸這個 handler（D1），否則拋錯。
    """
    if note_type not in handler.supported_models:
        raise NoteNotOwnedByHandlerError(f"{note_type} 的筆記不歸「{handler.title}」負責")


def _permission(operation: Operation) -> dict[str, object]:
    """Return a permission entry for the generic read; a denied entry carries the capability's reason.

    回傳通用讀取的權限項目；不允許時附上能力宣告的原因。
    """
    return {"allowed": operation.supported, "reason": None if operation.supported else operation.reason}
