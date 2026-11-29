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

from pydantic import Field, StringConstraints, field_validator

from app.core.exceptions import JsonItemChangedError, JsonListEmptyError
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.services import avatar_service
from app.services.media_names import MediaFileName
from app.services.task_handlers.base import ActionParams, note_field_values
from app.services.task_handlers.shared.trilingual_lang import LANG_DISPLAY, lang_from_field

if TYPE_CHECKING:
    from app.services.card_service import CardService

#: The Chinese names of the speaking cards' JSON fields (a trilingual field adds its language).
#: 口說卡 JSON 欄位的中文名稱（三語卡的欄位另外接上語言）。
FIELD_TITLES = {"References": "參考範本", "Recordings": "歷史錄音", "Prompt_Audios": "正面語音"}

#: An optional avatar: a media file name, or blank for none.
#: 選填的頭像：媒體檔名，空白表示不用頭像。
AvatarName = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^([\w.\-]{1,120})?$")]

#: The speaker's name (free text from TG or the web; blank means the default ``User``).
#: 說話者名稱（TG 或網頁的自由文字；空白表示預設的 ``User``）。
SpeakerName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]

#: An index into a list: a number from 0, or ``last``.
#: 清單的序號：從 0 起算的數字，或 ``last``。
EntryIndex = Annotated[int, Field(ge=0)] | Literal["last"]

#: Where ``add_audio`` puts a clip: a number from 0, or ``last`` / ``none`` for the end (the card links use both).
#: ``add_audio`` 放音檔的位置：從 0 起算的數字，或 ``last``／``none`` 表示最後（卡面連結兩種都用）。
END_SLOTS = ("last", "none")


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
    """``add_recording``: append one scored recording (built by TG's voice flow as a ``RecordingItem``).

    ``add_recording``：追加一筆評分過的錄音（TG 的語音流程以 ``RecordingItem`` 產生）。
    """

    recording: dict[str, object]


class AddAudioParams(ActionParams):
    """``add_audio``: add one audio clip, with its speaker and avatar, to a list (card_face_deep_links plan B3).

    ``add_audio``：在清單加一筆音檔，附說話者與頭像（card_face_deep_links 計畫書 B3）。

    ``audio`` and ``avatar`` may be a web upload (``POST /media``): the web API stores it in Anki only when the
    action succeeds. ``avatar`` may also be one of the built-in avatars (``GET /avatars``), which the action
    copies into Anki itself. Each card checks ``field_name`` and ``index`` (see the handlers).

    ``audio`` 與 ``avatar`` 可以填網頁上傳（``POST /media``）的檔名：網頁 API 在動作成功時才存進 Anki。``avatar``
    也可以是內建頭像（``GET /avatars``），由動作自己複製進 Anki。``field_name`` 與 ``index`` 由各卡片檢查
    （見各 handler）。
    """

    field_name: str = Field(description="要加到哪一欄（Prompt_Audios、References，三語卡是 References_XX）")
    index: str = Field(
        default="last", description="位置：從 0 起算的數字、last 或 none（最後）；三語卡的 Prompt_Audios 是語言碼"
    )
    audio: MediaFileName = Field(description="音檔檔名（網頁上傳的檔名，或已經在 Anki 裡的檔名）")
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
    """``delete_entry``: delete one entry of a list (card_face_deep_links plan B2; replaces ``delete_recording``).

    ``delete_entry``：刪掉清單的一筆（card_face_deep_links 計畫書 B2；取代 ``delete_recording``）。

    Each card declares which fields allow it (see the handlers).

    哪些欄位能刪由各卡片宣告（見各 handler）。
    """

    field_name: str = Field(description="要刪哪一欄的一筆")
    index: EntryIndex = Field(description="第幾筆（從 0 起算），或 last（最後一筆）")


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

    Args:
        index: the index (not an end slot)
            位置（不是「最後」）
        field_name: the field, for the message
            欄位（訊息用）

    Returns:
        the number
        數字

    Raises:
        JsonItemChangedError: if the index is not a number from 0
            若位置不是從 0 起算的數字
    """
    if not (index.isascii() and index.isdigit()):
        raise JsonItemChangedError(f"{field_title(field_name)}沒有第 {index} 筆，請重新整理卡片後再試。")
    return int(index)


async def append_reference_audio(
    card_service: CardService, note_id: int, field_name: str, params: AddAudioParams
) -> None:
    """Add a clip to one reference answer (``References`` or a trilingual ``References_XX``), then write the field.

    在一筆參考回答（``References`` 或三語卡的 ``References_XX``）加一個音檔，寫回欄位。

    An end slot means the last answer. A list with no answers, or an index past the end, is refused rather than
    silently writing nothing (the card is probably stale).

    「最後」是最後一筆回答。清單沒有回答，或序號超出範圍，就拒絕，不會默默什麼都沒寫（多半是卡片畫面還沒更新）。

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
        AnkiFieldCorruptedError: if the field cannot be parsed (it is not overwritten)
            若欄位解析不了（不覆寫）
        JsonItemChangedError: if there is no such answer
            若沒有那一筆回答
    """
    items = await AnkiJsonFieldManager.safe_read_list(card_service, note_id, field_name)
    position = len(items) - 1 if end_slot(params.index) else slot_number(params.index, field_name)
    if not 0 <= position < len(items) or not isinstance(items[position], dict):
        raise JsonItemChangedError(f"{field_title(field_name)}沒有這一筆，請重新整理卡片後再試。")
    reference = items[position]
    if not isinstance(reference.get("audios"), list):
        reference["audios"] = []
    reference["audios"].append(params.entry())
    await store_avatar(card_service, params)
    await AnkiJsonFieldManager.update_field(card_service, note_id, field_name, items)


async def store_avatar(card_service: CardService, params: AddAudioParams) -> None:
    """Copy a built-in avatar into Anki's media before an audio entry that uses it is written.

    寫入用到內建頭像的音檔之前，先把頭像複製進 Anki 的媒體。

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


def locate_entry(raw: str, field_name: str, index: int | str) -> tuple[list[object], int]:
    """Find the entry a delete link points at (the rules of TG's former ``_handle_delete_entry``).

    找出刪除連結指的那一筆（原本 TG ``_handle_delete_entry`` 的規則）。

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
        index: a number from 0 or ``last`` (a number in text, as from TG, is accepted)
            從 0 起算的數字或 ``last``（也收 TG 送來的數字字串）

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
    position = index if isinstance(index, int) else int(index) if str(index).isdigit() else -1
    if not 0 <= position < len(items):
        raise JsonItemChangedError("這筆資料已不存在（卡片畫面可能還沒更新），請同步後再看。")
    return items, position


async def read_entry(card_service: CardService, note_id: int, field_name: str, index: int | str) -> object:
    """Read the entry a delete link points at, without changing anything (TG shows it after deleting).

    讀出刪除連結指的那一筆，不做任何修改（TG 刪除後顯示它）。

    Args:
        card_service: the card service
            卡片服務
        note_id: the note ID
            筆記 ID
        field_name: the field
            欄位
        index: see :func:`locate_entry`
            見 ``locate_entry``

    Returns:
        the entry
        那一筆

    Raises:
        AnkiFieldCorruptedError: see :func:`locate_entry`
            見 ``locate_entry``
        JsonItemChangedError: see :func:`locate_entry`
            見 ``locate_entry``
        NoteNotFoundError: if the note does not exist
            若筆記不存在
    """
    raw = note_field_values(await card_service.get_note(note_id)).get(field_name, "")
    items, position = locate_entry(raw, field_name, index)
    return items[position]


async def delete_entry(card_service: CardService, note_id: int, params: DeleteEntryParams) -> object:
    """Delete one entry and write the field back (HTML-escaped by the shared writer; S065).

    刪掉一筆並寫回欄位（共用寫入器會做 HTML 轉義；S065）。

    The caller checks that the field may be deleted from.

    欄位能不能刪由呼叫端檢查。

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
        JsonItemChangedError: see :func:`locate_entry` (nothing is written)
            見 ``locate_entry``（什麼都沒寫）
    """
    raw = note_field_values(await card_service.get_note(note_id)).get(params.field_name, "")
    items, position = locate_entry(raw, params.field_name, params.index)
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
