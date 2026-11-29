"""The named actions shared by speaking cards (coach and trilingual): parameter models and the entry rules.

口說卡（對話卡、三語對話卡）共用的具名動作：參數模型與清單項目的規則。

card_face_deep_links plan B2, B3. Each card's handler declares which fields an action may touch; the rules
here (how an index is read, when an entry counts as gone, what an audio entry looks like) are shared by TG and
the web API, so neither writes them a second time.

card_face_deep_links 計畫書 B2、B3。各卡片的 handler 宣告動作能動哪些欄位；這裡的規則（序號怎麼讀、什麼時候
算這一筆不在了、一筆音檔長什麼樣子）由 TG 與網頁 API 共用，兩邊都不再各寫一份。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field, StrictInt, StringConstraints, field_validator

from app.core.exceptions import (
    AnkiFieldCorruptedError,
    InvalidNoteFieldsError,
    JsonItemChangedError,
    JsonListEmptyError,
)
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.schemas.speaking import RecordingItem
from app.services import avatar_service
from app.services.media_names import MEDIA_FILE_NAME_PATTERN, MediaFileName
from app.services.task_handlers.base import ActionParams, note_field_values
from app.services.task_handlers.shared.trilingual_lang import LANG_DISPLAY, lang_from_field

if TYPE_CHECKING:
    from app.services.card_service import CardService

#: The Chinese names of the speaking cards' JSON fields (a trilingual field adds its language). TG's replies
#: (``bot/utils/texts._FIELD_LABELS``, which also escapes them for Telegram) and the web
#: (``frontend/src/lib/noteActions.ts`` ``FIELD_TITLES``, with ``LANGS`` for ``LANG_DISPLAY``) use the same names;
#: keep the three in step.
#: 口說卡 JSON 欄位的中文名稱（三語卡的欄位另外接上語言）。TG 的回覆（``bot/utils/texts._FIELD_LABELS``，另外為
#: Telegram 轉義）與網頁（``frontend/src/lib/noteActions.ts`` 的 ``FIELD_TITLES``，``LANGS`` 對應 ``LANG_DISPLAY``）
#: 用同樣的名稱，三份要一致。
FIELD_TITLES = {"References": "參考範本", "Recordings": "歷史錄音", "Prompt_Audios": "正面語音"}

#: An optional avatar: a media file name (the same rule as ``MediaFileName``), or blank for none.
#: 選填的頭像：媒體檔名（規則同 ``MediaFileName``），空白表示不用頭像。
AvatarName = Annotated[str, StringConstraints(strip_whitespace=True, pattern=f"^({MEDIA_FILE_NAME_PATTERN})?$")]

#: The longest speaker name (TG asks again rather than failing the write).
#: 說話者名稱的長度上限（TG 會請使用者重打，不讓寫入失敗）。
SPEAKER_MAX_LENGTH = 200

#: The speaker's name (free text from TG or the web; blank means the default ``User``).
#: 說話者名稱（TG 或網頁的自由文字；空白表示預設的 ``User``）。
SpeakerName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=SPEAKER_MAX_LENGTH)]

#: An index into a list: a number from 0 (a real integer: ``true`` or ``"3"`` are refused), or ``last``.
#: 清單的序號：從 0 起算的數字（要是真的整數：``true``、``"3"`` 都不收），或 ``last``。
EntryIndex = Annotated[StrictInt, Field(ge=0)] | Literal["last"]

#: Where ``add_audio`` puts a clip: a number from 0, or ``last`` / ``none`` for the end (the card links use both).
#: ``add_audio`` 放音檔的位置：從 0 起算的數字，或 ``last``／``none`` 表示最後（卡面連結兩種都用）。
END_SLOTS = ("last", "none")

#: The rule for such a position (ASCII digits only, so ``int()`` reads exactly what was checked).
#: 這種位置的規則（只收 ASCII 數字，``int()`` 讀到的就是檢查過的）。
AUDIO_SLOT_PATTERN = r"^([0-9]+|last|none)$"

#: A position for ``add_audio`` (see ``END_SLOTS``).
#: ``add_audio`` 的位置（見 ``END_SLOTS``）。
AudioSlot = Annotated[str, StringConstraints(pattern=AUDIO_SLOT_PATTERN)]


def field_title(field_name: str) -> str:
    """Return the Chinese name of a speaking card's JSON field, with the language for a trilingual field.

    回傳口說卡 JSON 欄位的中文名稱；三語卡的欄位帶語言（例如「參考範本（日）」）。

    Args:
        field_name: the Anki field name
            Anki 欄位名稱

    Returns:
        the name, or the field name itself when it is not a known field
        名稱；不認得的欄位原樣回傳
    """
    lang = lang_from_field(field_name)
    if lang:
        base = field_name.rsplit("_", 1)[0]
        return f"{FIELD_TITLES.get(base, base)}（{LANG_DISPLAY[lang]}）"
    return FIELD_TITLES.get(field_name, field_name)


class AddRecordingParams(ActionParams):
    """``add_recording``: append one scored recording, in the one shape recordings have (``RecordingItem``).

    ``add_recording``：追加一筆評分過的錄音，形狀只有一種（``RecordingItem``）。
    """

    recording: RecordingItem


class AddAudioParams(ActionParams):
    """``add_audio``: add one audio clip, with its speaker and avatar, to a list (card_face_deep_links plan B3).

    ``add_audio``：在清單加一筆音檔，附說話者與頭像（card_face_deep_links 計畫書 B3）。

    From the web, ``audio`` must be an audio upload and ``avatar`` an image upload (``POST /media``), a built-in avatar
    (``GET /avatars``) or blank (checked by the service layer through ``ACTION_MEDIA``); uploads are stored in Anki
    only when the action succeeds. TG passes files already in Anki (its recording, its photos). A built-in avatar is
    copied into Anki by the action itself. Each card checks ``field_name`` and ``index`` (see the handlers).

    網頁的 ``audio`` 要是音檔上傳，``avatar`` 要是圖片上傳（``POST /media``）、內建頭像（``GET /avatars``）或空白
    （服務層依 ``ACTION_MEDIA`` 檢查）；上傳在動作成功時才存進 Anki。TG 傳的是已經在 Anki 裡的檔案（它的錄音、
    它的照片）。內建頭像由動作自己複製進 Anki。``field_name`` 與 ``index`` 由各卡片檢查（見各 handler）。
    """

    field_name: str = Field(description="要加到哪一欄（Prompt_Audios、References，三語卡是 References_XX）")
    index: str = Field(
        default="last", description="位置：從 0 起算的數字、last 或 none（最後）；三語卡的 Prompt_Audios 是語言碼"
    )
    audio: MediaFileName = Field(description="音檔檔名（網頁要填 POST /media 上傳的音檔）")
    speaker: SpeakerName = Field(default="User", description="說話者名稱；空白時是 User")
    avatar: AvatarName = Field(default="", description="頭像檔名（內建頭像或網頁上傳的圖片）；空白表示不用頭像")

    @field_validator("index", mode="before")
    @classmethod
    def _index_text(cls, value: object) -> object:
        """Accept a number as well as text (the web sends numbers, TG sends text).

        數字也收（網頁送數字，TG 送文字）。
        """
        return str(value) if isinstance(value, int) and not isinstance(value, bool) else value

    @field_validator("speaker")
    @classmethod
    def _default_speaker(cls, value: str) -> str:
        """Use ``User`` for a blank speaker, as TG does when the avatar is skipped.

        空白的說話者改成 ``User``（和 TG 不用頭像時一樣）。
        """
        return value or "User"

    def entry(self) -> dict[str, str]:
        """Return the audio entry to store: the clip, its speaker and its avatar.

        回傳要存的一筆音檔：音檔、說話者與頭像。

        Returns:
            ``{"audio", "speaker", "avatar"}``
            ``{"audio", "speaker", "avatar"}``
        """
        return {"audio": self.audio, "speaker": self.speaker, "avatar": self.avatar}


class DeleteEntryParams(ActionParams):
    """``delete_entry``: delete one entry of a list (card_face_deep_links plan B2).

    ``delete_entry``：刪掉清單的一筆（card_face_deep_links 計畫書 B2）。

    Each card declares which fields allow it (see the handlers). ``expected`` is the entry as the caller saw it:
    when given and the entry at ``index`` is no longer exactly that (it was deleted or changed elsewhere, so the
    index now points at another one), nothing is deleted. Without it only the index is checked.

    哪些欄位能刪由各卡片宣告（見各 handler）。``expected`` 是呼叫端看到的那一筆：有給、而序號上那一筆已經不是它
    （別處刪過或改過，序號指到了別筆）時什麼都不刪。沒給時只看序號。
    """

    field_name: str = Field(description="要刪哪一欄的一筆")
    index: EntryIndex = Field(description="第幾筆（從 0 起算），或 last（最後一筆）")
    expected: dict[str, object] | None = Field(
        default=None, description="看到的那一筆（原樣送回）；序號上那一筆已經不是它時不刪，回 409"
    )


def end_slot(index: str) -> bool:
    """Return whether an ``add_audio`` index means "at the end".

    回傳 ``add_audio`` 的位置是不是「最後」。

    Args:
        index: the index
            位置

    Returns:
        ``True`` for ``last`` or ``none``
        ``last`` 或 ``none`` 時為 ``True``
    """
    return index in END_SLOTS


def slot_number(index: str, field_name: str) -> int:
    """Return an ``add_audio`` index as a number, refusing anything else.

    把 ``add_audio`` 的位置轉成數字；不是數字就拒絕。

    The parameter models already check the format (``AudioSlot``); this guards callers that skip them.

    參數模型已經檢查過格式（``AudioSlot``）；這裡防的是沒經過模型的呼叫端。

    Args:
        index: the index (not an end slot)
            位置（不是「最後」）
        field_name: the field, for the message
            欄位（訊息用）

    Returns:
        the number
        數字

    Raises:
        InvalidNoteFieldsError: if the index is not a number from 0
            若位置不是從 0 起算的數字
    """
    if not (index.isascii() and index.isdigit()):
        raise InvalidNoteFieldsError(f"{field_title(field_name)}的位置要是從 0 起算的數字、last 或 none：{index}")
    return int(index)


async def append_reference_audio(
    card_service: CardService, note_id: int, field_name: str, params: AddAudioParams
) -> None:
    """Add a clip to one reference answer (``References`` or a trilingual ``References_XX``), then write the field.

    在一筆參考回答（``References`` 或三語卡的 ``References_XX``）加一個音檔，寫回欄位。

    An end slot means the last answer. A list with no answers, or an index past the end, is refused rather than
    silently writing nothing (the card is probably stale). A built-in avatar is copied into Anki first
    (:func:`store_avatar`).

    「最後」是最後一筆回答。清單沒有回答，或序號超出範圍，就拒絕，不會默默什麼都沒寫（多半是卡片畫面還沒更新）。
    內建頭像會先複製進 Anki（``store_avatar``）。

    Args:
        card_service: the card service
            卡片服務
        note_id: the note ID
            筆記 ID
        field_name: the references field
            參考回答的欄位
        params: the validated parameters
            驗證後的參數

    Raises:
        AnkiConnectError: if reading, storing the avatar, or writing fails
            若讀取、存頭像或寫入失敗
        AnkiFieldCorruptedError: if the field cannot be parsed, or that answer is not an object (it is not
            overwritten)
            若欄位解析不了，或那一筆回答不是物件（不覆寫）
        JsonItemChangedError: if there is no such answer
            若沒有那一筆回答
        OSError: if the built-in avatar file cannot be read
            若讀不到內建頭像檔
    """
    items = await AnkiJsonFieldManager.safe_read_list(card_service, note_id, field_name)
    position = len(items) - 1 if end_slot(params.index) else slot_number(params.index, field_name)
    if not 0 <= position < len(items):
        raise JsonItemChangedError(f"{field_title(field_name)}沒有這一筆，請重新整理卡片後再試。")
    reference = items[position]
    if not isinstance(reference, dict):
        raise AnkiFieldCorruptedError(f"{field_title(field_name)}第 {position + 1} 筆的格式不對（不是物件），請在 Anki 修正。")
    if not isinstance(reference.get("audios"), list):
        reference["audios"] = []
    reference["audios"].append(params.entry())
    await store_avatar(card_service, params)
    await AnkiJsonFieldManager.update_field(card_service, note_id, field_name, items)


async def store_avatar(card_service: CardService, params: AddAudioParams) -> None:
    """Copy a built-in avatar into Anki's media before an audio entry that uses it is written.

    寫入用到內建頭像的音檔之前，先把頭像複製進 Anki 的媒體。

    Doing it first means the card never points at an avatar that is not there. Any other name is left alone: a web
    upload is stored by ``media_commit``, and a TG photo is already in Anki.

    先存，卡片就不會指到不存在的頭像。其他名稱不處理：網頁上傳由 ``media_commit`` 存，TG 的照片本來就在 Anki 裡。

    Args:
        card_service: the card service
            卡片服務
        params: the validated parameters
            驗證後的參數

    Raises:
        AnkiConnectError: if storing fails
            若存檔失敗
        OSError: if the avatar file cannot be read
            若讀不到頭像檔
    """
    await avatar_service.store_avatar(card_service.anki_client, params.avatar)


def locate_entry(raw: str, field_name: str, index: int | Literal["last"]) -> tuple[list[object], int]:
    """Find the entry a delete link points at; shared by TG's delete links and the web.

    找出刪除連結指的那一筆；TG 的刪除連結與網頁共用。

    The field is parsed with the shared parser, which accepts both stored formats (HTML-escaped from the voice
    flow, raw JSON from import scripts; S065). ``last`` is the last entry. An index past the end usually means
    the card view is stale (an entry was just deleted and the indices shifted).

    以共用解析器讀取欄位，兩種既存格式都吃（語音流程寫的 HTML 轉義、匯入腳本直寫的原始 JSON；S065）。
    ``last`` 是最後一筆。序號超出範圍多半代表卡片畫面還沒更新（剛刪過一筆，序號已位移）。

    Args:
        raw: the field's raw value
            欄位的原始值
        field_name: the field, for the messages
            欄位（訊息用）
        index: a number from 0, or ``last``
            從 0 起算的數字，或 ``last``

    Returns:
        the parsed list and the index of the entry in it
        解析好的清單與那一筆的序號

    Raises:
        AnkiFieldCorruptedError: if the field cannot be parsed
            若欄位解析不了
        JsonItemChangedError: if the entry is not there (the card view is stale)
            若那一筆不在了（卡片畫面還沒更新）
        JsonListEmptyError: if the field has no entries for ``last``, or is blank
            若 ``last`` 時欄位已經沒有資料，或欄位是空白
    """
    title = field_title(field_name)
    if not raw.strip():
        raise JsonListEmptyError(f"{title}已經沒有資料。")
    items = AnkiJsonFieldManager.parse_field_string(raw)
    if index == "last":
        if not items:
            raise JsonListEmptyError(f"{title}已經沒有資料。")
        return items, len(items) - 1
    if not 0 <= index < len(items):
        raise JsonItemChangedError("這筆資料已不存在（卡片畫面可能還沒更新），請同步後再看。")
    return items, index


async def delete_entry(card_service: CardService, note_id: int, params: DeleteEntryParams) -> object:
    """Delete one entry and write the field back (HTML-escaped by the shared writer; S065).

    刪掉一筆並寫回欄位（共用寫入器會做 HTML 轉義；S065）。

    The caller checks that the field may be deleted from (the cards' ``_DeleteEntry`` models list the fields).

    欄位能不能刪由呼叫端檢查（各卡片的 ``_DeleteEntry`` 模型列出欄位）。

    Args:
        card_service: the card service
            卡片服務
        note_id: the note ID
            筆記 ID
        params: the validated parameters
            驗證後的參數

    Returns:
        the deleted entry
        刪掉的那一筆

    Raises:
        AnkiFieldCorruptedError: see :func:`locate_entry` (nothing is written)
            見 ``locate_entry``（什麼都沒寫）
        JsonItemChangedError: see :func:`locate_entry`, or the entry is no longer ``expected`` (nothing is written)
            見 ``locate_entry``，或那一筆已經不是 ``expected``（什麼都沒寫）
    """
    raw = note_field_values(await card_service.get_note(note_id)).get(params.field_name, "")
    items, position = locate_entry(raw, params.field_name, params.index)
    if params.expected is not None and items[position] != params.expected:
        raise JsonItemChangedError("這一筆已經變了（別處刪過或改過），請重新整理卡片後再試。")
    removed = items.pop(position)
    await AnkiJsonFieldManager.update_field(card_service, note_id, params.field_name, items)
    return removed


def entry_preview(item: object) -> str:
    """Return the text that identifies an entry to the user: its content, else its date, else the whole entry.

    回傳讓使用者認出那一筆的文字：內容，沒有就日期，再沒有就整筆。

    Args:
        item: the entry
            那一筆

    Returns:
        the text (not escaped)
        文字（未轉義）
    """
    if isinstance(item, dict):
        return str(item.get("content", item.get("date", str(item))))
    return str(item)
