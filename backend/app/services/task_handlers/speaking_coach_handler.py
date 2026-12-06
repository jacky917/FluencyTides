"""Speaking coach handler module.

口說教練任務處理器（Speaking Coach Handler）模組。

Handles creation and listing of speaking cards such as Speaking_Coach_Dark, and updates of JSON fields such as
Recordings, References, and Prompt_Audios.

負責 Speaking_Coach_Dark 等口說卡片的建立、列表讀取，
以及 Recordings / References / Prompt_Audios 等 JSON 欄位的更新。
"""

import json
import logging
import uuid
from collections.abc import Mapping
from datetime import date
from typing import TYPE_CHECKING, Annotated, Any, Literal, override

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.core.config import settings
from app.core.exceptions import FluencyTidesError, HandlerOperationUnsupportedError
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.schemas.language import LANG_CODE_PATTERN, TargetLanguage, normalize_language_code
from app.services.task_handlers.base import BaseHandler
from app.services.task_handlers.capabilities import (
    CreateCapability,
    CreatorCapabilities,
    GraphCapability,
    HandlerCapabilities,
    Operation,
)
from app.services.recording_eval import RECORDING_EVAL_COACH
from app.services.task_handlers.creator import BaseCreator
from app.services.task_handlers.registry import register_creator, register_handler
from app.services.task_handlers.shared import audio_actions
from app.services.task_handlers.shared.audio_actions import DELETE_AUDIO, DeleteAudioParams
from app.services.task_handlers.shared import speaking_actions
from app.services.task_handlers.shared.recording_spec import RecordingEvaluation, RecordingTarget
from app.services.task_handlers.shared.field_language import guess_locale
from app.services.task_handlers.shared.tts_source import context_fields, field_plain_text, reference_text, require_text
from app.services.task_handlers.shared.speaking_actions import (
    AddAudioParams,
    AddRecordingParams,
    AudioSlot,
    DeleteEntryParams,
)

if TYPE_CHECKING:
    from app.services.card_service import CardService
    from app.services.relation_service import RelationService

logger = logging.getLogger(__name__)

#: The named actions shared by speaking cards (speaking cards and trilingual speaking cards): TG's recordings,
#: audio uploads and delete links, and the web (card_face_deep_links plan B2, B3).
#: 口說卡（對話卡、三語對話卡）共用的具名動作：TG 的錄音、上傳音檔與刪除連結，以及網頁（card_face_deep_links
#: 計畫書 B2、B3）。
SPEAKING_ACTIONS = ("add_audio", "add_recording", "delete_entry", DELETE_AUDIO)


class _DeleteEntry(DeleteEntryParams):
    """``delete_entry`` on a speaking card: ``Recordings``, ``References`` or ``Prompt_Audios``.

    對話卡的 ``delete_entry``：``Recordings``、``References`` 或 ``Prompt_Audios``。
    """

    field_name: Literal["Recordings", "References", "Prompt_Audios"] = Field(description="要刪哪一欄的一筆")


class _DeleteAudio(DeleteAudioParams):
    """``delete_audio`` on a speaking card: a prompt clip, or a clip of one reference answer.

    對話卡的 ``delete_audio``：一段正面語音，或某筆參考回答的一段語音。
    """

    field_name: Literal["Prompt_Audios", "References"] = Field(description="哪一欄的語音")


class _AddAudio(AddAudioParams):
    """``add_audio`` on a speaking card: ``Prompt_Audios`` or ``References``, at a number, ``last`` or ``none``.

    對話卡的 ``add_audio``：``Prompt_Audios`` 或 ``References``，位置是數字、``last`` 或 ``none``。
    """

    field_name: Literal["Prompt_Audios", "References"] = Field(description="要加到哪一欄")
    index: AudioSlot = Field(
        default="last",
        description="位置：從 0 起算的數字，或 last、none（最後）；Prompt_Audios 的數字超過筆數時接在最後",
    )

# 參考回答的上限：只防前端 bug 或手動呼叫 API 寫進超大內容，與三語對話卡相同
MAX_REFERENCES = 100
MAX_REFERENCE_LENGTH = 2000

#: One reference answer (must not be empty after stripping surrounding whitespace).
#: 一筆參考回答（去掉前後空白後不能是空的）。
ReferenceText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_REFERENCE_LENGTH)]


class SpeakingCoachCreateParams(BaseModel):
    """The create parameters of a speaking card (D3).

    對話卡的建立參數（D3）。

    ``tg_bot`` is not here; the service layer passes it as a keyword argument.

    ``tg_bot`` 不在這裡，由服務層的關鍵字參數傳入。
    """

    prompt: str = Field(
        min_length=1,
        title="目標台詞",
        description="口說情境對白的目標台詞",
        json_schema_extra={"x-ui": "textarea"},
    )
    context: str = Field(
        default="", title="情境", description="情境描述（選填）", json_schema_extra={"x-ui": "textarea"}
    )
    target_language: str = Field(
        default=TargetLanguage.EN_US.value,
        title="目標語言",
        description="BCP-47 語言代碼，例如 en-US、ja-JP、zh-TW",
        pattern=LANG_CODE_PATTERN,
        examples=[TargetLanguage.EN_US.value, TargetLanguage.JA_JP.value, TargetLanguage.ZH_TW.value],
    )
    references: list[ReferenceText] = Field(
        default_factory=list,
        max_length=MAX_REFERENCES,
        title="參考回答",
        description="一行一筆（選填）；之後在 TG 錄音評分時可以對照",
        json_schema_extra={"x-ui": "lines"},
    )

    @field_validator("references", mode="before")
    @classmethod
    def _drop_blank(cls, value: object) -> object:
        """Drop blank entries (the web sends one per line, and blank lines do not count).

        去掉空白的一筆（網頁一行一筆，空行不算）。
        """
        if isinstance(value, list):
            return [item for item in value if not (isinstance(item, str) and not item.strip())]
        return value

    @field_validator("target_language")
    @classmethod
    def _normalize(cls, value: str) -> str:
        """Normalize the language code the same way as the TG flow (``ja-jp`` → ``ja-JP``).

        與 TG 流程相同的正規化（``ja-jp`` → ``ja-JP``）。
        """
        normalized = normalize_language_code(value)
        if normalized is None:
            raise ValueError(f"無法辨識的語言代碼：{value}")
        return normalized


def _recording_target(field_name: str, fields: Mapping[str, Any]) -> RecordingTarget | None:
    """Return how to score a recording for a speaking-coach card (only ``Recordings`` can be recorded).

    回傳對話卡錄音的評分方式（只有 ``Recordings`` 能錄音）。

    The shared evaluation prompt is used and the reference answers are in ``References``; the target language comes
    from :meth:`SpeakingCoachHandler.field_language`.

    用共用的評分提示詞，參考答案在 ``References``；目標語言由 ``SpeakingCoachHandler.field_language`` 決定。

    Args:
        field_name: the field the recording goes into
            錄音要寫進的欄位
        fields: the note's fields (unused)
            筆記的欄位（用不到）

    Returns:
        the target, or ``None`` for any other field
        評分方式；其他欄位為 ``None``
    """
    if field_name != "Recordings":
        return None
    return RecordingTarget(template="prompts/audio_evaluator.j2", reference_field="References")


#: The fields whose content is in the card's target language (the prompt, the answers, and their audio and recordings).
#: 內容是卡片目標語言的欄位（題目、參考回答，以及它們的音檔與錄音）。
_TARGET_LANGUAGE_FIELDS = frozenset({"Prompt", "Prompt_Audios", "References", "Recordings"})


@register_handler
class SpeakingCoachHandler(BaseHandler):
    """Speaking coach task handler.

    口說教練任務處理器。

    Supports speaking cards such as Speaking_Coach_Dark, managing updates of complex JSON fields (Recordings);
    creation is ``SpeakingCoachCreator``.

    支援 Speaking_Coach_Dark 等口說卡片，管理複雜 JSON 欄位（Recordings）的更新；建立見
    ``SpeakingCoachCreator``。
    """

    CAPABILITIES = HandlerCapabilities(
        update_fields=Operation(reason="對話卡的欄位修改尚未開放"),
        delete=Operation(reason="對話卡的刪除尚未開放"),
        actions=SPEAKING_ACTIONS,
        graph=GraphCapability(reason="口說卡沒有知識圖譜"),
    )
    ACTION_PARAMS = {
        "add_audio": _AddAudio,
        "add_recording": AddRecordingParams,
        "delete_entry": _DeleteEntry,
        DELETE_AUDIO: _DeleteAudio,
    }
    #: The JSON lists: written only through the named actions, and read back parsed for the web.
    #: JSON 清單：只經具名動作寫入，網頁讀到的是解析好的內容。
    JSON_FIELDS = ("Recordings", "References", "Prompt_Audios")
    ACTION_MEDIA = {"add_audio": {"audio": "audio", "avatar": "avatar"}}
    #: Recordings are written only by TG's scoring flow; the web must say which entry it is deleting.
    #: 錄音只由 TG 的評分流程寫入；網頁刪除時一定要說明是哪一筆。
    INTERNAL_ACTIONS = ("add_recording",)
    WEB_REQUIRED_PARAMS = {"delete_entry": ("expected",), DELETE_AUDIO: ("expected",)}
    RECORDING_EVAL = RecordingEvaluation(RECORDING_EVAL_COACH, _recording_target)

    @override
    def field_language(self, field_name: str, fields: Mapping[str, Any]) -> str | None:
        """Return the card's ``Target_Language``, or judge it from the prompt when it is blank.

        回傳卡片的 ``Target_Language``；空白時從題目判斷。

        One card practises one language, so every target-language field (the prompt, the answers, their audio and the
        recordings) shares it. Most existing cards were created before the field existed and leave it blank (62 of 63
        on 2026-12-03), so the prompt is judged, falling back to the first reference answer.

        一張卡練一種語言，所以目標語言的欄位（題目、參考回答、它們的音檔與錄音）都一樣。大部分既有的卡在這個欄位出現之前
        就建了，這裡是空白（2026-12-03 時 63 張裡 62 張），所以改看題目，題目空的話看第一筆參考回答。
        """
        if field_name not in _TARGET_LANGUAGE_FIELDS:
            return None
        locale = field_plain_text(fields, "Target_Language")
        if locale:
            return locale
        text = field_plain_text(fields, "Prompt")
        if not text:
            try:
                text = reference_text(fields, "References", "0", "參考回答")
            except FluencyTidesError:
                text = ""
        return guess_locale(text)

    @override
    def tts_text(self, field_name: str, index: str, fields: Mapping[str, Any]) -> str | None:
        """Read the prompt for ``Prompt_Audios``, or one reference answer for ``References``.

        ``Prompt_Audios`` 念題目；``References`` 念某一筆參考回答（``none``／``last`` 是最後一筆）。
        """
        if field_name == "Prompt_Audios":
            return require_text(field_plain_text(fields, "Prompt"), "題目")
        if field_name == "References":
            return reference_text(fields, "References", index, "參考回答")
        return None

    @override
    def tts_context(self, field_name: str, index: str, fields: Mapping[str, Any]) -> Mapping[str, str]:
        """Give the scenario for the prompt, and the prompt with its scenario for a reference answer.

        題目給情境；參考回答給題目與情境。
        """
        if field_name == "Prompt_Audios":
            return context_fields(fields, ("Context",))
        if field_name == "References":
            return context_fields(fields, ("Prompt", "Context"))
        return {}

    @property
    @override
    def handler_name(self) -> str:
        """The handler name used in URLs.

        處理器名稱，出現在網址裡。
        """
        return "speaking_coach"

    @property
    @override
    def title(self) -> str:
        """The Chinese display title.

        中文名稱。
        """
        return "對話卡"

    @property
    @override
    def supported_models(self) -> list[str]:
        """The Anki note types this handler owns.

        這個處理器負責的 Anki 筆記類型。
        """
        return ["Speaking_Coach_Dark"]

    @override
    async def execute_update(
        self,
        card_service: "CardService",
        relation_service: "RelationService",
        note_id: int,
        parameters: dict
    ) -> None:
        """Run a named action: add a recording or an audio clip, or delete one entry.

        執行具名動作：新增錄音或音檔，或刪掉一筆。

        Supported ``parameters`` (models in ``ACTION_PARAMS``):

        - ``{"action": "add_recording", "recording": {"date": "...", "score": 90, ...}}``
        - ``{"action": "add_audio", "field_name": "Prompt_Audios" | "References", "index": ..., "audio": ...}``
          (optionally ``speaker`` and ``avatar``; ``index`` ``"last"`` or ``"none"`` means the end; for
          ``Prompt_Audios`` a number inserts there (past the end means at the end), for ``References`` it picks the
          answer and past the end is refused)
        - ``{"action": "delete_entry", "field_name": "Recordings" | "References" | "Prompt_Audios", "index": ...}``
          (``index`` a number from 0 or ``"last"``)

        parameters 支援（模型見 ``ACTION_PARAMS``）：

        - ``{"action": "add_recording", "recording": {"date": "...", "score": 90, ...}}``
        - ``{"action": "add_audio", "field_name": "Prompt_Audios" | "References", "index": ..., "audio": ...}``
          （可另帶 ``speaker``、``avatar``；``index`` 為 ``"last"`` 或 ``"none"`` 表示最後；``Prompt_Audios`` 的數字
          表示插在那裡（超過筆數就接在最後），``References`` 的數字表示哪一筆回答（超出範圍拒絕））
        - ``{"action": "delete_entry", "field_name": "Recordings" | "References" | "Prompt_Audios", "index": ...}``
          （``index`` 為從 0 起算的數字或 ``"last"``）

        Args:
            card_service: the card service
                卡片服務
            relation_service: the relation service (unused)
                關聯服務（不使用）
            note_id: the target note ID
                目標 Note ID
            parameters: the update parameters (must contain ``action``)
                更新參數（需含 ``action``）

        Raises:
            AnkiConnectError: if reading or writing Anki fails
                若讀寫 Anki 失敗
            AnkiFieldCorruptedError: if the list to change cannot be parsed (it is not overwritten)
                若要改的清單解析不了（不覆寫）
            HandlerOperationUnsupportedError: if the action is not supported
                若 action 不支援
            InvalidNoteFieldsError: if the parameters do not match the action's model
                若參數不符動作的模型
            JsonItemChangedError: if the entry to change or delete is not there, or no longer the one expected (the
                card is probably stale)
                若要改或刪的那一筆不在了，或已經不是預期的那一筆（多半是卡片畫面還沒更新）
            OSError: if the built-in avatar file cannot be read
                若讀不到內建頭像檔
        """
        action = parameters.get("action")
        if action == "add_recording":
            recording = self.parse_action(parameters)
            recordings = await AnkiJsonFieldManager.safe_read_list(card_service, note_id, "Recordings")
            recordings.append(recording.recording.model_dump())
            await AnkiJsonFieldManager.update_field(card_service, note_id, "Recordings", recordings)
            logger.info("已更新口說卡片 %d 的 Recordings 欄位 (目前 %d 筆)", note_id, len(recordings))
        elif action == "delete_entry":
            entry = self.parse_action(parameters)
            await speaking_actions.delete_entry(card_service, note_id, entry)
            logger.info("已刪除口說卡片 %d 的 %s 第 %s 筆", note_id, entry.field_name, entry.index)
        elif action == DELETE_AUDIO:
            clip = self.parse_action(parameters)
            await audio_actions.delete_audio(card_service, note_id, clip)
            logger.info("已刪除口說卡片 %d 的 %s 一段語音（%s, %s）", note_id, clip.field_name, clip.index, clip.audio_index)
        elif action == "add_audio":
            audio = self.parse_action(parameters)
            if audio.field_name == "References":
                await speaking_actions.append_reference_audio(card_service, note_id, "References", audio)
            else:
                items = await AnkiJsonFieldManager.safe_read_list(card_service, note_id, "Prompt_Audios")
                if speaking_actions.end_slot(audio.index):
                    items.append(audio.entry())
                else:
                    # 超過筆數時 list.insert 接在最後（題目音檔沒有「哪一筆」的問題，和參考回答不同）
                    items.insert(int(audio.index), audio.entry())
                await speaking_actions.store_avatar(card_service, audio)
                await AnkiJsonFieldManager.update_field(card_service, note_id, "Prompt_Audios", items)
            logger.info("已新增音檔 %s 到 %s (索引 %s)", audio.audio, audio.field_name, audio.index)
        else:
            raise HandlerOperationUnsupportedError(f"{self.title}不支援動作：{action}")


@register_creator
class SpeakingCoachCreator(BaseCreator):
    """Creates speaking cards from a form (web and TG).

    以表單建立對話卡（網頁與 TG）。

    The card's reference answers come from the form; the recordings and prompt audios start empty.

    卡片的參考回答來自表單；錄音與題目音檔一開始是空的。
    """

    HANDLER = "speaking_coach"
    CAPABILITIES = CreatorCapabilities(
        create=CreateCapability(
            supported=True,
            channels=("web", "tg"),
            flow="form",
            deck="selected",
            note_type="Speaking_Coach_Dark",
        ),
    )
    CREATE_PARAMS = SpeakingCoachCreateParams
    CREATE_TAGS = ("Speaking_Coach", "HandlerGenerated")

    @property
    @override
    def creator_name(self) -> str:
        """The creator name used in create URLs.

        creator 名稱，出現在建卡網址裡。
        """
        return "speaking_coach"

    @override
    async def execute_create(
        self,
        card_service: "CardService",
        relation_service: "RelationService",
        deck_name: str,
        model_name: str,
        parameters: dict
    ) -> list[int]:
        """Create one speaking card with the given reference answers.

        建立一張口說卡片。

        Reference answers are written from the parameters (with today's date, enabled, and no audio); the
        recordings and prompt audios start as empty lists.

        參考回答依參數寫入（補上今天、啟用、沒有音檔），錄音與題目音檔為空陣列。

        Args:
            card_service: the card service
                卡片服務
            relation_service: the relation service (unused)
                關聯服務（不使用）
            deck_name: the target deck
                目標牌組
            model_name: the target note type
                目標模型
            parameters: the parameters validated by ``SpeakingCoachCreateParams``, plus ``tg_bot``
                ``SpeakingCoachCreateParams`` 驗證後的參數與 ``tg_bot``

        Returns:
            the created note ID, as a one-element list
            建立成功的 Note ID（單元素陣列）
        """
        prompt_text = parameters.get("prompt", "")
        context_text = parameters.get("context", "")
        target_language = parameters.get("target_language", "en-US")
        tg_bot = parameters.get("tg_bot", settings.TG_BOT_USERNAME or "")
        
        # 產生唯一 UUID 作為卡片 ID
        card_id = str(uuid.uuid4())

        # 預設的空 JSON 陣列字串
        empty_json_array = json.dumps([], ensure_ascii=False)
        # 每筆的形狀與 TG 建卡相同（app/schemas/speaking.py 的 ReferenceItem）；寫入方式與三語對話卡相同，
        # 經 HTML 轉義（內容可能含 <、&；TG 舊流程沒轉義，卡片與 TG 的讀取兩種都吃）
        today = date.today().isoformat()
        references = [
            {"date": today, "content": content, "status": 1, "audios": []}
            for content in parameters.get("references") or []
        ]

        fields = {
            "Card_ID": card_id,
            "Prompt": prompt_text,
            "Context": context_text,
            "Prompt_Audios": empty_json_array,
            "Recordings": empty_json_array,
            "References": AnkiJsonFieldManager.serialize(references),
            "Target_Language": target_language,
            "TG_Bot": tg_bot
        }

        # 將透過 CardService 的嚴格欄位檢查後寫入 Anki
        logger.info("建立口說任務卡片 (Model: %s) -> Prompt: %s", model_name, prompt_text)
        note_id = await card_service.create_note(
            deck_name=deck_name,
            model_name=model_name,
            fields=fields,
            tags=list(self.CREATE_TAGS),
        )
        return [note_id]
