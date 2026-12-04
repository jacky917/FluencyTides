"""Deleting one audio clip from a card (long-pressing its avatar on the card face): shared by TG and the web.

刪掉卡片上的一段語音（在卡面長按它的頭像）：TG 與網頁共用。

An audio clip is ``{"audio", "speaker", "avatar"}`` (a trilingual prompt clip also has ``lang``). It sits either
directly in an audio list (``Prompt_Audios``, ``Answer_Audios``, ``Phrase_Audios``) or in the ``audios`` of one
reference answer (``References``, ``References_XX``); in the second case ``index`` picks the answer and
``audio_index`` the clip. Only the entry is removed: the mp3 stays in Anki's media until "Check Media" clears it, as
with every other delete.

一段語音是 ``{"audio", "speaker", "avatar"}``（三語卡的正面語音另有 ``lang``）。它直接放在音檔清單裡
（``Prompt_Audios``、``Answer_Audios``、``Phrase_Audios``），或放在某一筆參考回答的 ``audios`` 裡
（``References``、``References_XX``）；後者用 ``index`` 選回答、``audio_index`` 選音檔。只拿掉那一筆：mp3 留在 Anki
的媒體裡，等「檢查媒體」清掉，和其他刪除一樣。
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Annotated

from pydantic import Field, StrictInt, model_validator

from app.core.exceptions import AnkiFieldCorruptedError, JsonItemChangedError, JsonListEmptyError
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.services.task_handlers.base import ActionParams, note_field_values
from app.services.task_handlers.shared.speaking_actions import field_title

if TYPE_CHECKING:
    from app.services.card_service import CardService

#: The name of the action, declared by every card with audio avatars.
#: 動作名稱；有語音頭像的卡片都會宣告。
DELETE_AUDIO = "delete_audio"

#: A position in a list: a real integer from 0.
#: 清單裡的位置：從 0 起算的真正整數。
Position = Annotated[StrictInt, Field(ge=0)]

#: The Chinese name of each audio field (a trilingual field adds its language; see ``field_title``).
#: 每個音檔欄位的中文名稱（三語卡的欄位另外接上語言，見 ``field_title``）。
_AUDIO_FIELD_TITLES = {"Answer_Audios": "改寫後說法的語音", "Phrase_Audios": "目標片語的語音"}


def in_references(field_name: str) -> bool:
    """Whether a field keeps its clips inside reference answers (``References``, ``References_XX``).

    欄位的音檔是否放在參考回答裡（``References``、``References_XX``）。
    """
    return field_name == "References" or field_name.startswith("References_")


class DeleteAudioParams(ActionParams):
    """``delete_audio``: delete one audio clip (one avatar on the card face).

    ``delete_audio``：刪掉一段語音（卡面上的一個頭像）。

    Each card lists the fields it allows (see the handlers). ``audio_index`` is given exactly for the reference
    fields. ``expected`` is the clip as the caller saw it: when the clip at that place is no longer exactly that
    (deleted or changed elsewhere, so the place now holds another clip), nothing is deleted.

    哪些欄位能刪由各卡片列出（見各 handler）。只有參考回答的欄位要給 ``audio_index``。``expected`` 是呼叫端看到的那段
    語音：那個位置上的語音已經不是它（別處刪過或改過，位置上換成別段）時什麼都不刪。
    """

    field_name: str = Field(description="哪一欄的語音")
    index: Position = Field(description="音檔清單裡的第幾段；參考回答的欄位是第幾筆回答（從 0 起算）")
    audio_index: Position | None = Field(
        default=None, description="參考回答的欄位才有：那筆回答的第幾段語音（從 0 起算）"
    )
    expected: dict[str, object] | None = Field(
        default=None, description="看到的那段語音（原樣送回）；位置上那段已經不是它時不刪，回 409"
    )

    @model_validator(mode="after")
    def _audio_index_for_references(self) -> DeleteAudioParams:
        """Require ``audio_index`` for the reference fields, and refuse it elsewhere.

        參考回答的欄位一定要有 ``audio_index``，其他欄位不能有。
        """
        if in_references(self.field_name) != (self.audio_index is not None):
            wanted = "要" if in_references(self.field_name) else "不能"
            raise ValueError(f"{self.field_name} {wanted}帶 audio_index")
        return self


def locate_audio(raw: str, field_name: str, index: int, audio_index: int | None) -> tuple[list[object], list[object], int]:
    """Find a clip: the parsed field, the list holding the clip, and the clip's position in it.

    找出一段語音：解析好的欄位、裝著它的清單，以及它在清單裡的位置。

    Args:
        raw: the field's raw value
            欄位的原始值
        field_name: the field, for the messages
            欄位（訊息用）
        index: the clip's position, or for a reference field the answer's
            語音的位置；參考回答的欄位是回答的位置
        audio_index: the clip's position in the answer's ``audios`` (reference fields only)
            語音在那筆回答 ``audios`` 裡的位置（只有參考回答的欄位）

    Returns:
        the parsed field, the list holding the clip (the field itself, or the answer's ``audios``), the position
        解析好的欄位、裝著語音的清單（欄位本身或那筆回答的 ``audios``）、位置

    Raises:
        AnkiFieldCorruptedError: if the field cannot be parsed, or the answer or the clip is not an object
            若欄位解析不了，或那筆回答、那段語音不是物件
        JsonItemChangedError: if there is no clip there (the card view is stale)
            若那裡沒有語音（卡片畫面還沒更新）
        JsonListEmptyError: if the field is blank
            若欄位是空白
    """
    title = audio_field_title(field_name)
    if not raw.strip():
        raise JsonListEmptyError(f"{title}已經沒有資料。")
    items = AnkiJsonFieldManager.parse_field_string(raw)
    stale = JsonItemChangedError("這段語音已經不在了（卡片畫面可能還沒更新），請同步後再看。")
    if not 0 <= index < len(items):
        raise stale
    holder: list[object] = items
    position = index
    if audio_index is not None:
        reference = items[index]
        if not isinstance(reference, dict):
            raise AnkiFieldCorruptedError(f"{title}第 {index + 1} 筆的格式不對（不是物件），請在 Anki 修正。")
        audios = reference.get("audios")
        if not isinstance(audios, list) or not 0 <= audio_index < len(audios):
            raise stale
        holder, position = audios, audio_index
    if not isinstance(holder[position], dict):
        raise AnkiFieldCorruptedError(f"{title}的這段語音格式不對（不是物件），請在 Anki 修正。")
    return items, holder, position


async def delete_audio(card_service: CardService, note_id: int, params: DeleteAudioParams) -> dict[str, object]:
    """Delete one clip and write the field back.

    刪掉一段語音並寫回欄位。

    The caller checks that the field may be deleted from (each card's ``_DeleteAudio`` model lists the fields).

    欄位能不能刪由呼叫端檢查（各卡片的 ``_DeleteAudio`` 模型列出欄位）。

    Args:
        card_service: the card service
            卡片服務
        note_id: the note ID
            筆記 ID
        params: the validated parameters
            驗證後的參數

    Returns:
        the deleted clip
        刪掉的那段語音

    Raises:
        AnkiConnectError: if reading or writing fails
            若讀寫失敗
        AnkiFieldCorruptedError: see :func:`locate_audio` (nothing is written)
            見 ``locate_audio``（什麼都沒寫）
        JsonItemChangedError: see :func:`locate_audio`, or the clip is no longer ``expected`` (nothing is written)
            見 ``locate_audio``，或那段語音已經不是 ``expected``（什麼都沒寫）
        JsonListEmptyError: see :func:`locate_audio`
            見 ``locate_audio``
    """
    raw = note_field_values(await card_service.get_note(note_id)).get(params.field_name, "")
    items, holder, position = locate_audio(raw, params.field_name, params.index, params.audio_index)
    if params.expected is not None and holder[position] != params.expected:
        raise JsonItemChangedError("這段語音已經變了（別處刪過或改過），請重新整理卡片後再試。")
    removed = holder.pop(position)
    await AnkiJsonFieldManager.update_field(card_service, note_id, params.field_name, items)
    return removed  # type: ignore[return-value]


def audio_fingerprint(clip: object) -> str:
    """Return a short fingerprint of a clip, so a TG button can check it still points at the same clip.

    回傳一段語音的短指紋，讓 TG 的按鈕確認自己指的還是同一段。

    Args:
        clip: the clip as stored
            存著的那段語音

    Returns:
        8 hex digits
        8 位十六進位數字
    """
    text = json.dumps(clip, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def audio_field_title(field_name: str) -> str:
    """Return the Chinese name of an audio field (``參考範本（日）``, ``正面語音``, ``改寫後說法的語音`` …).

    回傳音檔欄位的中文名稱（「參考範本（日）」「正面語音」「改寫後說法的語音」等）。
    """
    return _AUDIO_FIELD_TITLES.get(field_name) or field_title(field_name)
