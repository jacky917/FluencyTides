"""Telegram flow of the card face's "AI 語音" button (``ttsaudio`` links).

卡面「AI 語音」按鈕（``ttsaudio`` 連結）的 TG 流程。

Steps (plan ``tts_voicepeak_FEAT_2026-12-02.md`` §4.7):

1. ``/start ttsaudio-…`` (:func:`start_tts`): find the card, show the text and one button per voice (default first).
2. A voice button: "⏳ 生成語音中…", synthesize (with the reading style, when one was chosen) into the upload
   staging area, send the mp3 to listen to, with "存進卡片" / "換角色" / "取消".
3. "存進卡片": the staged file is stored in Anki and wrapped around the shared ``add_audio`` action
   (``committed_media``: the stored file is taken back out if the action fails); the speaker is the voice's name and
   the avatar the voice's built-in avatar if there is one.

Reading styles (plan ``tts_emotion_FEAT_2026-12-06.md`` §4.9): when some voice offers them, the voice list has a
"🎭 帶念法" switch. With it on, a voice that offers styles first gets a recommendation from the LLM ("⏳ 推薦念法中…"),
shown per sentence with its reason and "▶️ 用這個生成" / "➖ 不帶念法生成" / "🔄 換角色" / "✖️ 取消"; a styled synthesis
queues on the voice service, and its position is shown while it waits.

The phase (:class:`TTSPhase`, kept in ``UserState.action``) moves through ``tts_pick_voice`` (→ ``tts_recommending``
→ ``tts_confirm_style``) → ``tts_generating`` → ``tts_preview`` → ``tts_saving``; everything else of the flow is
:class:`_TTSFlow`, kept in ``UserState.extra``. Every button carries the flow's ID, so a button of an older flow (an
earlier card) never acts on the current one. A button pressed in the wrong phase is answered with a short alert and
does nothing, so double taps never recommend, synthesize or write twice; any exception, expected or not, puts the flow
back in a phase the user can act on (or ends it), so it never stays stuck in "recommending", "generating" or "saving".

步驟（計畫書 ``tts_voicepeak_FEAT_2026-12-02.md`` §4.7）：

1. ``/start ttsaudio-…``（``start_tts``）：找到卡片，顯示要念的文字與每個角色一個按鈕（預設角色排第一）。
2. 按角色：「⏳ 生成語音中…」，合成（選了念法時帶念法）到上傳暫存區，傳 mp3 試聽，附「存進卡片」「換角色」「取消」。
3. 「存進卡片」：暫存檔存進 Anki，包住共用的 ``add_audio`` 動作（``committed_media``：動作失敗就把存進去的檔案撤回）；
   說話者是角色名，有內建頭像就帶上。

念法（計畫書 ``tts_emotion_FEAT_2026-12-06.md`` §4.9）：有角色提供念法時，角色清單多一個「🎭 帶念法」開關。開著時，
有念法的角色先請 LLM 推薦（「⏳ 推薦念法中…」），逐句列出設定與理由，附「▶️ 用這個生成」「➖ 不帶念法生成」「🔄 換角色」
「✖️ 取消」；帶念法的合成會在語音服務排隊，等待時顯示排在第幾個。

階段（``TTSPhase``，存在 ``UserState.action``）依序是 ``tts_pick_voice``（→ ``tts_recommending`` →
``tts_confirm_style``）→ ``tts_generating`` → ``tts_preview`` → ``tts_saving``；流程的其他內容是 ``_TTSFlow``，
存在 ``UserState.extra``。每個按鈕都帶流程 ID，舊流程（前一張卡）的按鈕不會作用在目前的流程上。在不對的階段按按鈕
只會跳出簡短提示、什麼都不做，所以連點不會多推薦、多合成或多寫一次；任何例外（預期內外都算）都會讓流程回到使用者能
操作的階段（或結束），不會卡在「推薦中」「生成中」「存檔中」。
"""

import json
import logging
import secrets
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from typing import Any

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.bot.state import UserState, UserStateManager
from app.bot.utils import audio_previews as previews
from app.bot.utils.audio_previews import audio_previews
from app.bot.utils.callback_reply import answer_callback
from app.bot.utils.formatting import escape_tg
from app.bot.utils.texts import (
    ANKI_UNREACHABLE,
    CARD_NOT_FOUND,
    error_detail,
    field_label,
    state_minutes,
    sync_suffix,
)
from app.core.exceptions import FailureKind, FluencyTidesError, MediaUploadExpiredError
from app.core.exceptions.outbound import OutboundError
from app.core.template_engine import TemplateEngineError
from app.infrastructure.anki.client import AnkiClient, AnkiConnectError
from app.infrastructure.anki.search import field_term
from app.infrastructure.tts.base import OnProgress, TTSProgress
from app.infrastructure.tts.errors import TTSEngineError
from app.schemas.tg.deep_link import TTSAudioAction
from app.services import avatar_service, tts_service
from app.services.media_commit import committed_media
from app.services.media_staging import media_staging
from app.services.note_service import NoteService
from app.services.task_handlers.registry import handler_registry
from app.services.task_handlers.shared.tts_source import TTSSource
from app.infrastructure.tts.sentences import split_sentences
from app.services.tts_service import SynthesizedAudio
from app.services.tts_style import StyleRecommendation

logger = logging.getLogger(__name__)

router = Router(name="tts_router")


class TTSPhase(StrEnum):
    """Where one AI voice flow is; stored in ``UserState.action``.

    一個 AI 語音流程走到哪裡；存在 ``UserState.action``。
    """

    PICK = "tts_pick_voice"
    RECOMMENDING = "tts_recommending"
    CONFIRM_STYLE = "tts_confirm_style"
    GENERATING = "tts_generating"
    PREVIEW = "tts_preview"
    SAVING = "tts_saving"


#: The longest text shown above the voice buttons (the whole text is still read).
#: 角色按鈕上方最多顯示幾個字（念的仍是全文）。
_SHOWN_TEXT_CHARS = 300

#: Failures after which resending at once would only queue another synthesis (the first may still be running).
#: 這些失敗之後馬上重送只會多排一次合成（前一次可能還在跑）。
_NO_IMMEDIATE_RETRY = frozenset({FailureKind.TIMEOUT, FailureKind.OUTCOME_UNKNOWN})

TTS_EXPIRED_ALERT = "⌛ 已過期，請回 Anki 重新點「AI 語音」。"
TTS_BUSY_ALERT = "⏳ 正在處理，請稍候。"
TTS_RETRY = "請回 Anki 重新點「AI 語音」。"
_STALE = f"這次的 AI 語音已經過期或被新的取代。{TTS_RETRY}"


@dataclass(frozen=True)
class _TTSFlow:
    """Everything one AI voice flow remembers besides its phase; read from and written to ``UserState.extra``.

    一個 AI 語音流程除了階段以外記住的內容；讀寫 ``UserState.extra``。

    Attributes:
        flow_id: the ID carried by every button of this flow
            這個流程每個按鈕都帶的 ID
        note_id: the Anki note
            Anki 筆記
        field_name: the field the audio goes into
            音檔要寫進的欄位
        index: the slot index from the link
            連結上的位置
        source: the text, its language, the note type and the context (for reading styles)
            文字、語言、筆記類型與情境（念法要用）
        voices: (full voice ID, name, starred, offers reading styles) of each voice, in display order (unstarred
            first, then starred)
            每個角色的（完整 ID、名稱、是否標星號、有沒有念法），依顯示順序（沒標星號的在前、標星號的在後）
        clip: the synthesized clip waiting in the staging area; ``None`` until one is generated
            在暫存區等著的合成音檔；還沒生成時為 ``None``
        preview_id: the message that plays the clip, deleted once it has served (Telegram plays every audio message
            of a chat in a row, so old previews would play along); ``None`` when there is none
            播放試聽檔的那則訊息，用完就刪（Telegram 會把聊天室裡的音檔訊息接著播，舊的試聽會被一起播）；沒有時為
            ``None``
        style_on: whether "🎭 帶念法" is on: a voice with reading styles then gets a recommendation first
            「🎭 帶念法」是否開著：開著時，有念法的角色先推薦念法
        style: the recommended style as the engine's JSON, waiting for "▶️ 用這個生成"; ``None`` when there is none
            推薦的念法（引擎的 JSON），等著「▶️ 用這個生成」；沒有時為 ``None``
        style_voice: the index in ``voices`` that ``style`` was recommended for; ``None`` when ``style`` is ``None``
            ``style`` 是推薦給 ``voices`` 裡哪一個；沒有 ``style`` 時為 ``None``
    """

    flow_id: str
    note_id: int
    field_name: str
    index: str
    source: TTSSource
    voices: tuple[tuple[str, str, bool, bool], ...]
    clip: SynthesizedAudio | None = None
    preview_id: int | None = None
    style_on: bool = False
    style: dict[str, Any] | None = None
    style_voice: int | None = None

    @classmethod
    def from_state(cls, state: UserState) -> "_TTSFlow":
        """Read the flow from a user state written by :meth:`to_extra`.

        從 ``to_extra`` 寫入的使用者狀態讀出流程。
        """
        extra = state.extra
        # A flow saved before reading styles existed has two-element voices and no style keys: it reads as
        # "no styles", so a flow left open across a deploy keeps working.
        # 念法上線前存下的流程，角色只有兩個欄位、也沒有念法的鍵：讀成「沒有念法」，部署時開著的流程照樣能用。
        clip = json.loads(extra["clip"]) if extra.get("clip") else None
        source = TTSSource(
            text=extra["text"],
            language=extra["language"],  # type: ignore[arg-type]
            note_type=extra.get("note_type", ""),
            context=json.loads(extra["context"]) if extra.get("context") else {},
        )
        return cls(
            flow_id=extra["flow"],
            note_id=int(extra["note_id"]),
            field_name=extra["field_name"],
            index=extra["index"],
            source=source,
            voices=tuple(
                (str(v[0]), str(v[1]), len(v) > 2 and bool(v[2]), len(v) > 3 and bool(v[3]))
                for v in json.loads(extra["voices"])
            ),
            clip=SynthesizedAudio(**clip) if clip else None,
            preview_id=int(extra["preview"]) if extra.get("preview") else None,
            style_on=extra.get("style_on") == "1",
            style=json.loads(extra["style"]) if extra.get("style") else None,
            style_voice=int(extra["style_voice"]) if extra.get("style_voice") else None,
        )

    def to_extra(self) -> dict[str, str]:
        """Return the flow as the string mapping ``UserState.extra`` holds.

        把流程轉成 ``UserState.extra`` 存的字串對照。
        """
        extra = {
            "flow": self.flow_id,
            "note_id": str(self.note_id),
            "field_name": self.field_name,
            "index": self.index,
            "text": self.source.text,
            "language": self.source.language,
            "voices": json.dumps(self.voices, ensure_ascii=False),
        }
        if self.source.note_type:
            extra["note_type"] = self.source.note_type
        if self.source.context:
            extra["context"] = json.dumps(dict(self.source.context), ensure_ascii=False)
        if self.clip is not None:
            extra["clip"] = json.dumps(asdict(self.clip), ensure_ascii=False)
        if self.preview_id is not None:
            extra["preview"] = str(self.preview_id)
        if self.style_on:
            extra["style_on"] = "1"
        if self.style is not None and self.style_voice is not None:
            extra["style"] = json.dumps(self.style, ensure_ascii=False)
            extra["style_voice"] = str(self.style_voice)
        return extra

    def without_style(self) -> "_TTSFlow":
        """Return the flow without a recommended style (``style_on`` is kept).

        回傳沒有推薦念法的流程（``style_on`` 保留）。
        """
        return replace(self, style=None, style_voice=None)

    def button(self, verb: str, arg: str = "") -> str:
        """Return the callback data of one of this flow's buttons.

        回傳這個流程某個按鈕的 callback data。
        """
        return f"tts:{self.flow_id}:{verb}" + (f":{arg}" if arg else "")


def _store(manager: UserStateManager, chat_id: int, state: UserState, phase: TTSPhase, flow: _TTSFlow) -> None:
    """Write the phase and the flow back and restart the expiry, so a long synthesis does not run the flow out.

    寫回階段與流程，並重新計算有效期限，長時間合成不會讓流程過期。
    """
    state.action = phase
    state.extra = flow.to_extra()
    state.expires_at = None
    manager.set_state(chat_id, state)


def _is_current(manager: UserStateManager, chat_id: int, state: UserState) -> bool:
    """Whether ``state`` is still the user's state (not expired, not replaced by another flow).

    ``state`` 是否仍是使用者目前的狀態（沒過期、沒被別的流程取代）。
    """
    return manager.get_state(chat_id) is state


def _discard(flow: _TTSFlow) -> _TTSFlow:
    """Delete the flow's staged clip, if any, and return the flow without it.

    刪掉流程在暫存區的音檔（如果有），回傳沒有音檔的流程。
    """
    if flow.clip is not None:
        media_staging.discard(flow.clip.filename)
    return replace(flow, clip=None)


@contextmanager
def _restore_on_error(
    manager: UserStateManager, chat_id: int, state: UserState, on_error: TTSPhase | None
) -> Iterator[None]:
    """Put the flow back in ``on_error`` (or end it when ``None``) if anything raises, then re-raise.

    區塊內拋出任何例外時，把流程放回 ``on_error``（``None`` 時結束流程），再原樣往外拋。

    This keeps an unexpected error (a Telegram error, a bug) from leaving the flow stuck in "generating" or "saving";
    the global error handler then logs it and tells the user.

    避免未預期的錯誤（Telegram 的錯誤、程式錯誤）讓流程卡在「生成中」「存檔中」；之後由全域的錯誤處理記 log 並告知使用者。
    """
    try:
        yield
    except BaseException:
        if _is_current(manager, chat_id, state):
            flow = _discard(_TTSFlow.from_state(state))
            if on_error is None:
                manager.clear_state(chat_id)
            else:
                _store(manager, chat_id, state, on_error, flow)
        raise


#: The most voice buttons side by side in one row.
#: 一排最多並排幾個角色按鈕。
_VOICES_PER_ROW = 3


def _voice_keyboard(flow: _TTSFlow) -> InlineKeyboardMarkup:
    """Build the voice buttons side by side (starred ones marked ⭐, on the right) and a cancel button.

    角色按鈕並排（標星號的加 ⭐、排在右邊），加一個取消按鈕。

    The order is the web dialog's: unstarred voices on the left, starred ones on the right. When some voice offers
    reading styles, a "🎭 帶念法" switch sits between the voices and the cancel button.

    順序和網頁對話框相同：沒標星號的在左、標星號的在右。有角色提供念法時，角色與取消按鈕之間多一個「🎭 帶念法」開關。
    """
    buttons = [
        InlineKeyboardButton(text=("⭐ " if starred else "") + name, callback_data=flow.button("v", str(i)))
        for i, (_, name, starred, _) in enumerate(flow.voices)
    ]
    rows = [buttons[i : i + _VOICES_PER_ROW] for i in range(0, len(buttons), _VOICES_PER_ROW)]
    if any(styled for *_, styled in flow.voices):
        label = "🎭 帶念法：開" if flow.style_on else "🎭 帶念法：關"
        rows.append([InlineKeyboardButton(text=label, callback_data=flow.button("style"))])
    rows.append([InlineKeyboardButton(text="✖️ 取消", callback_data=flow.button("cancel"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _delete_preview(message: Message, flow: _TTSFlow) -> _TTSFlow:
    """Delete the flow's preview message, if any, and return the flow without it.

    刪掉流程的試聽訊息（如果有），回傳沒有試聽訊息的流程。

    A message that is already gone or too old to delete is left alone: the preview is only a convenience.

    已經不在或太舊不能刪的訊息就不管它：試聽訊息只是方便用的。
    """
    await audio_previews.discard(message.bot, message.chat.id, flow.preview_id)
    return replace(flow, preview_id=None)


#: What the "generated" notice turns into when the preview is taken back, by reason (see ``audio_previews``).
#: 試聽被撤回時，「生成好了」那則通知改成的內容，依原因（見 ``audio_previews``）。
_WITHDRAWN_REASONS = {
    previews.TIMEOUT: "超過 {minutes} 分鐘沒有存",
    previews.OTHER_ACTION: "在 TG 做了別的操作",
    previews.SHUTDOWN: "後端重新啟動",
}


def _on_withdrawn(
    manager: UserStateManager, message: Message, flow: _TTSFlow, name: str
) -> previews.OnWithdrawn:
    """Return what to do once the flow's preview is taken back: end the flow and say so in the notice.

    回傳流程的試聽被撤回之後要做的事：結束流程，並在通知裡說明。

    While the flow is in any phase but :attr:`TTSPhase.PREVIEW` (saving, generating again, back at the voice list),
    nothing is done: that step owns the flow and ends or resumes it itself. Otherwise the clip is dropped (without
    the preview its "存進卡片" button is gone too), the flow ends and the notice says why.

    流程不在 ``TTSPhase.PREVIEW`` 階段時（存檔中、重新生成中、回到角色清單）什麼都不做：流程歸那個步驟管，由它自己結束
    或接續。否則丟掉音檔（試聽沒了，「存進卡片」按鈕也跟著沒了）、結束流程，並在通知裡說明原因。

    Args:
        manager: the user state manager
            使用者狀態管理器
        message: the notice ("✅ 生成好了…") to rewrite
            要改寫的通知（「✅ 生成好了…」）
        flow: the flow that sent the preview
            傳出試聽的流程
        name: the voice's name, escaped for Telegram
            角色名，已為 Telegram 轉義
    """
    chat_id = message.chat.id

    async def withdrawn(reason: str) -> None:
        state = manager.get_state(chat_id)
        if state is not None and state.extra.get("flow") == flow.flow_id:
            if state.action != TTSPhase.PREVIEW:
                return
            _discard(_TTSFlow.from_state(state))
            manager.clear_state(chat_id)
        else:
            _discard(flow)
        why = _WITHDRAWN_REASONS.get(reason, "已經過期").format(minutes=round(previews.preview_seconds() / 60))
        try:
            await message.bot.edit_message_text(
                f"⌛ 試聽（{name}）已撤回：{why}。卡片沒有變動，{TTS_RETRY}",
                chat_id=chat_id,
                message_id=message.message_id,
            )
        except TelegramAPIError as error:
            logger.debug("AI 語音：改寫撤回通知失敗（%s）", error)

    return withdrawn


def _preview_keyboard(flow: _TTSFlow, save_label: str = "💾 存進卡片") -> InlineKeyboardMarkup:
    """Build the buttons under the clip to listen to.

    試聽音檔下面的按鈕。
    """
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=save_label, callback_data=flow.button("save"))],
        [
            InlineKeyboardButton(text="🔄 換角色重新生成", callback_data=flow.button("pick")),
            InlineKeyboardButton(text="✖️ 取消", callback_data=flow.button("cancel")),
        ],
    ])


def _other_choices(flow: _TTSFlow) -> list[InlineKeyboardButton]:
    """Return the "換角色" and "取消" buttons that close most messages of the flow.

    回傳流程大多數訊息最後一排的「換角色」與「取消」按鈕。
    """
    return [
        InlineKeyboardButton(text="🔄 換角色", callback_data=flow.button("pick")),
        InlineKeyboardButton(text="✖️ 取消", callback_data=flow.button("cancel")),
    ]


def _failure_keyboard(flow: _TTSFlow, voice_index: int, retry_now: bool, styled: bool) -> InlineKeyboardMarkup:
    """Build the buttons after a failed synthesis: try again (when that is safe), another voice, or cancel.

    合成失敗後的按鈕：重試（重送安全時才有）、換角色或取消。

    A styled synthesis retries with the same style, and also offers a new recommendation (the voice service may
    have changed what it takes) and reading without a style.

    帶念法的合成用同一個念法重試，也可以重新推薦（語音服務接受的念法可能變了），或改成不帶念法。
    """
    plain = flow.button("plain", str(voice_index))
    rows = []
    if retry_now:
        rows.append([InlineKeyboardButton(text="🔁 重試", callback_data=flow.button("go") if styled else plain)])
    if styled:
        rows.append([InlineKeyboardButton(text="🔄 重新推薦", callback_data=flow.button("v", str(voice_index)))])
        rows.append([InlineKeyboardButton(text="➖ 不帶念法生成", callback_data=plain)])
    rows.append(_other_choices(flow))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _confirm_keyboard(flow: _TTSFlow, voice_index: int) -> InlineKeyboardMarkup:
    """Build the buttons under a recommended style: use it, read without it, another voice, or cancel.

    推薦念法下面的按鈕：用這個生成、不帶念法生成、換角色或取消。
    """
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="▶️ 用這個生成", callback_data=flow.button("go"))],
        [InlineKeyboardButton(text="➖ 不帶念法生成", callback_data=flow.button("plain", str(voice_index)))],
        _other_choices(flow),
    ])


def _recommend_failed_keyboard(flow: _TTSFlow, voice_index: int, ask_again: bool) -> InlineKeyboardMarkup:
    """Build the buttons after a failed recommendation: read without a style, ask again, another voice, or cancel.

    推薦失敗後的按鈕：不帶念法生成、再推薦一次、換角色或取消。

    "🔁 再推薦一次" is left out when asking again cannot help (a broken prompt template).

    再問一次也沒用時（提示詞模板壞了）不給「🔁 再推薦一次」。
    """
    rows = [[InlineKeyboardButton(text="➖ 不帶念法生成", callback_data=flow.button("plain", str(voice_index)))]]
    if ask_again:
        rows.append([InlineKeyboardButton(text="🔁 再推薦一次", callback_data=flow.button("v", str(voice_index)))])
    rows.append(_other_choices(flow))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _pick_text(flow: _TTSFlow) -> str:
    """Return the message above the voice buttons: where the clip goes and the text it reads.

    回傳角色按鈕上方的訊息：音檔要放哪裡、要念的文字。
    """
    text = flow.source.text
    shown = text if len(text) <= _SHOWN_TEXT_CHARS else text[:_SHOWN_TEXT_CHARS] + "…"
    styled = "🎭 帶念法開著：有念法的角色會先由 AI 推薦念法，確認後才生成。\n" if flow.style_on else ""
    return (
        f"🔊 <b>AI 語音：{field_label(flow.field_name)}</b>\n"
        f"<blockquote>{escape_tg(shown, _SHOWN_TEXT_CHARS + 1)}</blockquote>\n"
        f"{styled}選一個角色（{state_minutes()} 分鐘內有效）："
    )


#: How much of a sentence the style recommendation quotes before its settings.
#: 念法建議裡，每句設定前面引用的句子最多幾個字。
_QUOTED_SENTENCE_CHARS = 20


def _style_text(name: str, sentences: list[str], recommendation: StyleRecommendation) -> str:
    """Return the message showing a recommended style: what changes, sentence by sentence, and why.

    回傳顯示推薦念法的訊息：逐句改了什麼，以及理由。

    One sentence gets one line; several list only the sentences that differ from the defaults.

    只有一句時一行帶過；多句時只列出和預設不同的句子。

    Args:
        name: the voice's name, escaped for Telegram
            角色名，已為 Telegram 轉義
        sentences: the sentences of the text, as the style numbers them
            文字切好的句子，和念法的編號一致
        recommendation: the recommendation
            推薦結果

    Returns:
        the message, HTML-escaped for Telegram, with the summary and the reason
        訊息，已為 Telegram 做 HTML 轉義，含設定摘要與理由
    """
    summary = recommendation.summary
    lines = [f"🎭 <b>念法建議（{name}）</b>"]
    if not any(summary):
        lines.append("這段照預設念就好。")
    elif len(summary) == 1:
        lines.append(escape_tg(summary[0]))
    else:
        for number, (sentence, line) in enumerate(zip(sentences, summary, strict=False), 1):
            if line:
                quoted = sentence if len(sentence) <= _QUOTED_SENTENCE_CHARS else sentence[:_QUOTED_SENTENCE_CHARS] + "…"
                lines.append(f"{number}. {escape_tg(quoted)}\n　→ {escape_tg(line)}")
        if not all(summary):
            lines.append("其他句照預設念。")
    if recommendation.reason:
        lines.append(f"💬 {escape_tg(recommendation.reason, 500)}")
    return "\n".join(lines)


#: The fewest seconds between two progress updates of a queued synthesis (Telegram limits message edits).
#: 排隊中的合成，兩次進度更新至少間隔幾秒（Telegram 限制編輯訊息的頻率）。
_PROGRESS_INTERVAL = 5.0


def _progress_text(progress: TTSProgress, label: str) -> str:
    """Return the "generating" message for one progress report.

    回傳某次進度回報對應的「生成中」訊息。
    """
    ahead = f"（前面還有 {progress.jobs_ahead} 個）" if progress.jobs_ahead > 0 else ""
    eta = f"約 {progress.remaining_seconds} 秒" if progress.remaining_seconds is not None else ""
    return f"⏳ 生成中{ahead}…{eta}（{label}）"


def _progress_reporter(message: Message, label: str, clock: Callable[[], float] = time.monotonic) -> OnProgress:
    """Return a callback that shows the queue position in ``message``, at most once every few seconds.

    回傳一個回調：在 ``message`` 顯示排隊狀況，每隔幾秒最多更新一次。

    The first report is shown at once; an unchanged text is never sent again. The engine logs and ignores a
    failed edit.

    第一次回報馬上顯示；文字沒變就不再送。編輯失敗由引擎記 log 後忽略。

    Args:
        message: the "generating" message to edit
            要編輯的「生成中」訊息
        label: what is being generated, already escaped (for example ``弦巻マキ，帶念法``)
            正在生成什麼，已轉義（例如 ``弦巻マキ，帶念法``）
        clock: the monotonic clock; replaced in tests
            單調時鐘；測試時替換
    """
    last_at: float | None = None
    shown = ""

    async def report(progress: TTSProgress) -> None:
        nonlocal last_at, shown
        now = clock()
        text = _progress_text(progress, label)
        if text == shown or (last_at is not None and now - last_at < _PROGRESS_INTERVAL):
            return
        last_at, shown = now, text
        await message.edit_text(text)

    return report


async def start_tts(
    message: Message,
    anki_client: AnkiClient,
    user_state_manager: UserStateManager,
    action: TTSAudioAction,
) -> None:
    """Handle ``/start ttsaudio-…``: show what will be read and the voices to choose from.

    處理 ``/start ttsaudio-…``：顯示要念的文字與可選的角色。

    Every failure is answered with its reason and leaves no state behind.

    所有失敗都回覆原因，不留下狀態。

    Args:
        message: the ``/start`` message
            ``/start`` 訊息
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
        user_state_manager: the user state manager
            使用者狀態管理器
        action: the parsed link
            解析好的連結
    """
    chat_id = message.chat.id
    try:
        note_ids = await anki_client.find_notes(field_term("Card_ID", action.card_id))
        notes = await anki_client.get_notes_info(notes=note_ids[:1]) if note_ids else []
    except AnkiConnectError as error:
        logger.error("AI 語音：讀取卡片 %s 失敗：%s", action.card_id, error)
        await message.answer(ANKI_UNREACHABLE)
        return
    if not notes:
        await message.answer(CARD_NOT_FOUND)
        return
    note = notes[0]
    handler = handler_registry.handler_for_note_type(note.modelName)
    if handler is None:
        logger.error("AI 語音：卡片 %s 的筆記類型 %r 沒有對應的 handler", action.card_id, note.modelName)
        await message.answer(f"❌ 後端不認得這種卡片（筆記類型 {escape_tg(note.modelName)}），無法生成 AI 語音。")
        return
    status = await message.answer("⏳ 讀取卡片中…")
    try:
        source = tts_service.source_for(
            handler, action.field_name, action.index, note.fields, note_type=note.modelName
        )
        choice = await tts_service.voice_choice(source)
    except FluencyTidesError as error:
        _log_failure(error, action.card_id, action.field_name, voice_id="")
        await status.edit_text(f"❌ {escape_tg(error.message)}")
        return
    flow = _TTSFlow(
        flow_id=secrets.token_hex(3),
        note_id=note.noteId,
        field_name=action.field_name,
        index=action.index,
        source=source,
        voices=tuple(
            (voice.full_id, voice.name, voice.full_id in choice.starred, tts_service.offers_style(voice))
            for voice in choice.voices
        ),
    )
    previous = user_state_manager.get_state(chat_id)
    if previous is not None and previous.action in tuple(TTSPhase):
        # A new card's AI voice replaces the previous flow: drop its clip and its preview message, so the chat keeps
        # only one clip to play.
        # 新一張卡的 AI 語音取代前一個流程：丟掉它的音檔與試聽訊息，聊天室裡只留一則可以播的試聽。
        await _delete_preview(message, _discard(_TTSFlow.from_state(previous)))
    state = UserState(action=TTSPhase.PICK, card_id=action.card_id, extra=flow.to_extra())
    user_state_manager.set_state(chat_id, state)
    await status.edit_text(_pick_text(flow), reply_markup=_voice_keyboard(flow))


def _log_failure(error: FluencyTidesError, card_id: str, field_name: str, voice_id: str) -> None:
    """Log a failure the user is shown, at a level that matches who has to act on it.

    記下使用者看到的失敗，等級依「誰要處理」決定。

    Settings and service faults are ERROR (someone has to fix something); the rest (a service that is off or busy,
    text that cannot be read, a card without an AI voice) is WARNING.

    設定與服務本身的錯是 ERROR（有人得去修）；其他（服務沒開或太忙、文字念不了、卡片沒有 AI 語音）是 WARNING。

    The kind of any outbound failure counts (the voice service's and the LLM service's alike). A broken prompt
    template is a deployment error: it is logged with its traceback, so the broken part can be found.

    任何對外請求失敗的類型都算（語音服務與 LLM 服務都一樣）。提示詞模板壞掉是部署錯誤：連同堆疊一起記，才找得到
    是哪一份壞了。
    """
    if isinstance(error, TemplateEngineError):
        logger.error(
            "AI 語音：念法提示詞模板有誤（card %s，欄位 %s，角色 %s）", card_id, field_name, voice_id or "-",
            exc_info=error,
        )
        return
    kind = error.kind if isinstance(error, OutboundError) else None
    level = logging.ERROR if kind in (FailureKind.CONFIG, FailureKind.UPSTREAM) else logging.WARNING
    logger.log(
        level, "AI 語音失敗（card %s，欄位 %s，角色 %s）[%s] %s",
        card_id, field_name, voice_id or "-", error.error_code, error.message,
    )


def _current(callback: CallbackQuery, manager: UserStateManager) -> tuple[UserState, _TTSFlow, list[str]] | None:
    """Return the user's state and flow when the button belongs to it, with the button's remaining parts.

    按鈕屬於使用者目前的流程時，回傳狀態、流程與按鈕其餘的部分。

    Returns ``None`` when the flow expired, another flow took over, or the button belongs to an older flow.

    流程過期、被別的流程取代，或按鈕屬於較舊的流程時回傳 ``None``。
    """
    parts = (callback.data or "").split(":")
    state = manager.get_state(callback.message.chat.id)
    if len(parts) < 3 or state is None or state.action not in tuple(TTSPhase):
        return None
    flow = _TTSFlow.from_state(state)
    if parts[1] != flow.flow_id:
        return None
    return state, flow, parts[2:]


def _voice_index(flow: _TTSFlow, arg: str) -> int | None:
    """Return the voice index a button names, or ``None`` when it names no voice of the flow.

    回傳按鈕指的角色位置；不是流程裡的角色時回傳 ``None``。
    """
    return int(arg) if arg.isdigit() and int(arg) < len(flow.voices) else None


@router.callback_query(F.data.regexp(r"^tts:[0-9a-f]+:v:\d+$"))
async def handle_voice(callback: CallbackQuery, user_state_manager: UserStateManager) -> None:
    """Pick a voice: recommend a style first when "🎭 帶念法" is on and the voice has styles, otherwise synthesize.

    選角色：「🎭 帶念法」開著而且角色有念法時先推薦念法，否則直接合成。

    Args:
        callback: the voice button (also "🔁 再推薦一次" and "🔄 重新推薦")
            角色按鈕（也是「🔁 再推薦一次」與「🔄 重新推薦」）
        user_state_manager: the user state manager
            使用者狀態管理器
    """
    current = _current(callback, user_state_manager)
    if current is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    state, flow, (_, arg) = current
    if state.action not in (TTSPhase.PICK, TTSPhase.CONFIRM_STYLE):
        await answer_callback(callback, TTS_BUSY_ALERT)
        return
    voice_index = _voice_index(flow, arg)
    if voice_index is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    # From the style screen this asks again ("🔄 重新推薦"); the old recommendation is dropped either way.
    # 從念法畫面按是重新推薦（「🔄 重新推薦」）；不論哪種，舊的推薦都丟掉。
    flow = flow.without_style()
    if flow.style_on and flow.voices[voice_index][3]:
        await _recommend(callback, user_state_manager, state, flow, voice_index)
    else:
        await _generate(callback, user_state_manager, state, flow, voice_index, style=None)


@router.callback_query(F.data.regexp(r"^tts:[0-9a-f]+:plain:\d+$"))
async def handle_plain(callback: CallbackQuery, user_state_manager: UserStateManager) -> None:
    """Synthesize with the voice's default reading ("➖ 不帶念法生成", and "🔁 重試" of a plain synthesis).

    用角色的預設念法合成（「➖ 不帶念法生成」，以及沒帶念法時的「🔁 重試」）。

    Args:
        callback: the button
            按鈕
        user_state_manager: the user state manager
            使用者狀態管理器
    """
    current = _current(callback, user_state_manager)
    if current is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    state, flow, (_, arg) = current
    if state.action not in (TTSPhase.PICK, TTSPhase.CONFIRM_STYLE):
        await answer_callback(callback, TTS_BUSY_ALERT)
        return
    voice_index = _voice_index(flow, arg)
    if voice_index is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    await _generate(callback, user_state_manager, state, flow.without_style(), voice_index, style=None)


@router.callback_query(F.data.regexp(r"^tts:[0-9a-f]+:go$"))
async def handle_go(callback: CallbackQuery, user_state_manager: UserStateManager) -> None:
    """Synthesize with the recommended style ("▶️ 用這個生成", and "🔁 重試" of a styled synthesis).

    用推薦的念法合成（「▶️ 用這個生成」，以及帶念法時的「🔁 重試」）。

    Args:
        callback: the button
            按鈕
        user_state_manager: the user state manager
            使用者狀態管理器
    """
    current = _current(callback, user_state_manager)
    if current is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    state, flow, _ = current
    if state.action != TTSPhase.CONFIRM_STYLE or flow.style is None or flow.style_voice is None:
        await answer_callback(callback, TTS_BUSY_ALERT)
        return
    await _generate(callback, user_state_manager, state, flow, flow.style_voice, style=flow.style)


@router.callback_query(F.data.regexp(r"^tts:[0-9a-f]+:style$"))
async def handle_style_switch(callback: CallbackQuery, user_state_manager: UserStateManager) -> None:
    """Turn "🎭 帶念法" on or off; it stays as set until the flow ends.

    開關「🎭 帶念法」；設定會保留到流程結束。

    Args:
        callback: the switch
            開關按鈕
        user_state_manager: the user state manager
            使用者狀態管理器
    """
    current = _current(callback, user_state_manager)
    if current is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    state, flow, _ = current
    if state.action != TTSPhase.PICK:
        await answer_callback(callback, TTS_BUSY_ALERT)
        return
    flow = replace(flow, style_on=not flow.style_on)
    _store(user_state_manager, callback.message.chat.id, state, TTSPhase.PICK, flow)
    await answer_callback(callback, "🎭 已開啟帶念法" if flow.style_on else "已關閉帶念法")
    await callback.message.edit_text(_pick_text(flow), reply_markup=_voice_keyboard(flow))


async def _recommend(
    callback: CallbackQuery, manager: UserStateManager, state: UserState, flow: _TTSFlow, voice_index: int
) -> None:
    """Ask the LLM for a reading style and show it with "▶️ 用這個生成" and the other choices.

    請 LLM 推薦念法，連同「▶️ 用這個生成」等選項顯示出來。

    A failure is shown with its reason and the flow goes back to picking, so the user can read without a style,
    ask again, or pick another voice.

    失敗時顯示原因，流程回到選角色，使用者可以不帶念法生成、再推薦一次或換角色。

    Args:
        callback: the pressed button
            被按的按鈕
        manager: the user state manager
            使用者狀態管理器
        state: the user's state, in ``PICK``
            使用者狀態，在 ``PICK``
        flow: the flow
            流程
        voice_index: the voice, an index in ``flow.voices``
            角色，``flow.voices`` 裡的位置
    """
    chat_id = callback.message.chat.id
    voice_id, voice_name, *_ = flow.voices[voice_index]
    name = escape_tg(voice_name)
    # The phase changes before the first await, so a second tap queued behind this one sees RECOMMENDING.
    # 在第一個 await 之前就換階段，排在後面的第二次點擊看到的就是 RECOMMENDING。
    _store(manager, chat_id, state, TTSPhase.RECOMMENDING, flow)
    with _restore_on_error(manager, chat_id, state, on_error=TTSPhase.PICK):
        await answer_callback(callback)
        await callback.message.edit_text(f"⏳ 推薦念法中…（{name}）")
        try:
            recommendation = await tts_service.recommend_style(flow.source, flow.field_name, voice_id)
        except FluencyTidesError as error:
            _log_failure(error, state.card_id, flow.field_name, voice_id)
            if not _is_current(manager, chat_id, state):
                await _tell_stale(callback, f"❌ 念法推薦失敗，而且{_STALE}")
                return
            _store(manager, chat_id, state, TTSPhase.PICK, flow)
            # A broken template does not fix itself, so asking again is not offered and its details stay in the log.
            # 模板壞了不會自己好，所以不給「再推薦一次」，細節留在 log。
            broken = isinstance(error, TemplateEngineError)
            reason = "念法的提示詞有誤，已經記錄下來" if broken else escape_tg(error.message)
            await callback.message.edit_text(
                f"❌ 念法推薦失敗：{reason}",
                reply_markup=_recommend_failed_keyboard(flow, voice_index, ask_again=not broken),
            )
            return
        if not _is_current(manager, chat_id, state):
            await _tell_stale(callback, f"⌛ {_STALE}")
            return
        flow = replace(flow, style=recommendation.style.to_json(), style_voice=voice_index)
        _store(manager, chat_id, state, TTSPhase.CONFIRM_STYLE, flow)
        await callback.message.edit_text(
            _style_text(name, split_sentences(flow.source.text), recommendation),
            reply_markup=_confirm_keyboard(flow, voice_index),
        )


async def _generate(
    callback: CallbackQuery,
    manager: UserStateManager,
    state: UserState,
    flow: _TTSFlow,
    voice_index: int,
    style: dict[str, Any] | None,
) -> None:
    """Synthesize with one voice (and ``style``, if given) and send the clip to listen to.

    用一個角色（有 ``style`` 時帶念法）合成，傳音檔試聽。

    A failure goes back to where the synthesis was started from: with a style, to ``tts_confirm_style`` (so
    "🔁 重試" uses it again, and "🔄 重新推薦" / "➖ 不帶念法生成" are offered), otherwise to ``tts_pick_voice``. A
    success drops the style from the flow, so "換角色" starts over from the voice list.

    失敗時回到發起合成的地方：帶念法時回到 ``tts_confirm_style``（「🔁 重試」沿用它，並提供「🔄 重新推薦」「➖ 不帶念法
    生成」），否則回到 ``tts_pick_voice``。成功後流程丟掉念法，所以「換角色」會從角色清單重來。

    Args:
        callback: the pressed button
            被按的按鈕
        manager: the user state manager
            使用者狀態管理器
        state: the user's state
            使用者狀態
        flow: the flow
            流程
        voice_index: the voice, an index in ``flow.voices``
            角色，``flow.voices`` 裡的位置
        style: the style as the engine's JSON (``flow.style``), or ``None`` for the default reading
            念法（引擎的 JSON，即 ``flow.style``）；``None`` 用預設念法
    """
    chat_id = callback.message.chat.id
    voice_id, voice_name, *_ = flow.voices[voice_index]
    name = escape_tg(voice_name)
    styled = style is not None
    label = f"{name}，帶念法" if styled else name
    back = TTSPhase.CONFIRM_STYLE if styled else TTSPhase.PICK
    # The phase changes before the first await, so a second tap queued behind this one sees GENERATING.
    # 在第一個 await 之前就換階段，排在後面的第二次點擊看到的就是 GENERATING。
    _store(manager, chat_id, state, TTSPhase.GENERATING, flow)
    with _restore_on_error(manager, chat_id, state, on_error=back):
        await answer_callback(callback)
        await callback.message.edit_text(f"⏳ 生成語音中…（{label}）")

        async def on_retry(attempt: int, total: int) -> None:
            await callback.message.edit_text(f"⏳ 重試中（{attempt}/{total}）…（{label}）")

        try:
            clip = await tts_service.synthesize(
                flow.source,
                voice_id,
                style=style,
                on_retry=on_retry,
                on_progress=_progress_reporter(callback.message, label) if styled else None,
            )
        except FluencyTidesError as error:
            _log_failure(error, state.card_id, flow.field_name, voice_id)
            if not _is_current(manager, chat_id, state):
                await _tell_stale(callback, f"❌ 生成失敗，而且{_STALE}")
                return
            _store(manager, chat_id, state, back, flow)
            # A style the service no longer takes (CONFIG: the voice changed) fails the same way when resent as is.
            # 服務已經不接受的念法（CONFIG：角色變了）原樣重送還是一樣失敗。
            no_retry = _NO_IMMEDIATE_RETRY | ({FailureKind.CONFIG} if styled else set())
            retry_now = not (isinstance(error, TTSEngineError) and error.kind in no_retry)
            await callback.message.edit_text(
                f"❌ {escape_tg(error.message)}",
                reply_markup=_failure_keyboard(flow, voice_index, retry_now, styled),
            )
            return
        flow = replace(flow.without_style(), clip=clip)
        if not _is_current(manager, chat_id, state):
            # The flow expired or another card's AI voice started while this one was being synthesized.
            # 合成期間流程過期了，或開始了另一張卡的 AI 語音。
            _discard(flow)
            await callback.message.edit_text(f"⌛ 這次的 AI 語音已經過期或被新的取代，音檔沒有保留。{TTS_RETRY}")
            return
        # Store the clip first: if reading it back fails, the restore below discards it.
        # 先把音檔記進狀態：讀回來失敗時，下面的還原會把它丟掉。
        _store(manager, chat_id, state, TTSPhase.PREVIEW, flow)
        audio = media_staging.read(clip.filename)
        if audio is None:
            raise FileNotFoundError(f"剛合成的音檔不在暫存區：{clip.filename}")
    with _restore_on_error(manager, chat_id, state, on_error=TTSPhase.PICK):
        await callback.message.edit_text(f"✅ 生成好了（{label}），請試聽：")
        preview = await callback.message.answer_audio(
            BufferedInputFile(audio, filename=f"{clip.speaker}.mp3"),
            title=flow.source.text[:60],
            performer=clip.speaker,
            thumbnail=_cover(clip.avatar),
            caption=f"要存進{field_label(flow.field_name)}嗎？（說話者與頭像：{escape_tg(clip.speaker, 50)}）",
            reply_markup=_preview_keyboard(flow),
        )
        if _is_current(manager, chat_id, state):
            _store(manager, chat_id, state, TTSPhase.PREVIEW, replace(flow, preview_id=preview.message_id))
        # Taken back after a while, or as soon as anything else happens in the chat (see audio_previews).
        # 過一段時間，或聊天室裡一有別的操作就撤回（見 audio_previews）。
        await audio_previews.track(
            callback.message.bot,
            chat_id,
            preview.message_id,
            own_prefix=flow.button(""),
            on_withdrawn=_on_withdrawn(manager, callback.message, flow, name),
        )


#: Telegram accepts an audio thumbnail only as a JPEG under 200 kB (and at most 320×320).
#: Telegram 的音檔縮圖只接受 200 kB 以下的 JPEG（最大 320×320）。
_COVER_MAX_BYTES = 200 * 1024


def _cover(avatar: str) -> BufferedInputFile | None:
    """Return the voice's avatar as the cover of the clip to listen to, or ``None`` when it cannot be one.

    回傳角色頭像當試聽音檔的封面；不能當封面時回傳 ``None``。

    The avatar folder holds 320×320 JPEGs cropped for the cards; anything else (a PNG, a large file, a missing file)
    is simply left out, because the cover is only a nicety.

    頭像資料夾放的是為卡片裁好的 320×320 JPEG；其他情況（PNG、太大、檔案不見）就不放封面，封面只是錦上添花。
    """
    path = avatar_service.avatar_path(avatar) if avatar else None
    if path is None or path.suffix.lower() not in (".jpg", ".jpeg"):
        return None
    try:
        data = path.read_bytes()
    except OSError:
        logger.warning("AI 語音：讀不到頭像 %s，試聽音檔不放封面", path, exc_info=True)
        return None
    return BufferedInputFile(data, filename=path.name) if len(data) <= _COVER_MAX_BYTES else None


@router.callback_query(F.data.regexp(r"^tts:[0-9a-f]+:save$"))
async def handle_save(
    callback: CallbackQuery,
    user_state_manager: UserStateManager,
    anki_client: AnkiClient,
    note_service: NoteService,
) -> None:
    """Store the clip in Anki and add it to the card with ``add_audio``.

    把音檔存進 Anki，用 ``add_audio`` 加到卡片上。

    Args:
        callback: the save button
            存檔按鈕
        user_state_manager: the user state manager
            使用者狀態管理器
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
        note_service: the note service; the write and the sync go through it
            筆記服務；寫入與同步經過它
    """
    current = _current(callback, user_state_manager)
    if current is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    state, flow, _ = current
    if state.action != TTSPhase.PREVIEW or flow.clip is None:
        await answer_callback(callback, TTS_BUSY_ALERT)
        return
    chat_id = callback.message.chat.id
    clip = flow.clip
    _store(user_state_manager, chat_id, state, TTSPhase.SAVING, flow)
    with _restore_on_error(user_state_manager, chat_id, state, on_error=None):
        await answer_callback(callback)
        await _remove_buttons(callback)
        status = await callback.message.answer("⏳ 寫入 Anki 中…")
        params = {
            "field_name": flow.field_name,
            "index": flow.index,
            "audio": clip.filename,
            "speaker": clip.speaker,
            "avatar": clip.avatar,
        }
        try:
            async with committed_media(anki_client, media_staging, [clip.filename]):
                warning = await note_service.run_action(flow.note_id, "add_audio", params)
        except MediaUploadExpiredError:
            logger.warning("AI 語音：試聽檔已不在暫存區（card %s，%s）", state.card_id, clip.filename)
            flow = replace(await _delete_preview(callback.message, flow), clip=None)
            _store(user_state_manager, chat_id, state, TTSPhase.PICK, flow)
            await status.edit_text(
                "⌛ 試聽的音檔已經過期（超過一天或後端重新部署過），請重新選角色生成：", reply_markup=_voice_keyboard(flow)
            )
            return
        except AnkiConnectError as error:
            # The staged clip is kept (committed_media takes back what it stored), so saving can simply be retried.
            # 暫存的音檔還在（committed_media 會撤回它存進去的檔案），可以直接再存一次。
            logger.error("AI 語音：寫回 Anki 失敗（card %s，欄位 %s）：%s", state.card_id, flow.field_name, error)
            _store(user_state_manager, chat_id, state, TTSPhase.PREVIEW, flow)
            await status.edit_text(
                f"❌ 寫回 Anki 失敗：{error_detail(error)}\n音檔還在，可以再存一次。",
                reply_markup=_preview_keyboard(flow, save_label="💾 再存一次"),
            )
            return
        except (FluencyTidesError, OSError) as error:
            logger.error(
                "AI 語音：寫回 Anki 失敗（card %s，欄位 %s）：%s", state.card_id, flow.field_name, error,
                exc_info=isinstance(error, OSError),
            )
            await _delete_preview(callback.message, _discard(flow))
            user_state_manager.clear_state(chat_id)
            await status.edit_text(f"❌ 寫回 Anki 失敗：{error_detail(error)}\n{TTS_RETRY}")
            return
        user_state_manager.clear_state(chat_id)
        # The clip is in the card now: the preview would only play along with later ones.
        # 音檔已經在卡片上了：留著試聽訊息只會和之後的試聽接著播。
        await _delete_preview(callback.message, flow)
        await status.edit_text(
            f"✅ 已加入{field_label(flow.field_name)}（說話者：{escape_tg(clip.speaker, 50)}）{sync_suffix(warning)}"
        )


@router.callback_query(F.data.regexp(r"^tts:[0-9a-f]+:pick$"))
async def handle_pick_again(callback: CallbackQuery, user_state_manager: UserStateManager) -> None:
    """Drop the clip and any recommended style, and show the voice buttons again.

    丟掉音檔與推薦的念法，重新顯示角色按鈕。

    Works from the voice list, the style screen and the preview; in any other phase it only shows a busy alert.

    在角色清單、念法畫面與試聽時都可以按；其他階段只會跳出「忙碌中」的提示。

    Args:
        callback: the "換角色" button
            「換角色」按鈕
        user_state_manager: the user state manager
            使用者狀態管理器
    """
    current = _current(callback, user_state_manager)
    if current is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    state, flow, _ = current
    if state.action not in (TTSPhase.PICK, TTSPhase.CONFIRM_STYLE, TTSPhase.PREVIEW):
        await answer_callback(callback, TTS_BUSY_ALERT)
        return
    flow = _discard(flow).without_style()
    _store(user_state_manager, callback.message.chat.id, state, TTSPhase.PICK, replace(flow, preview_id=None))
    await answer_callback(callback)
    await _remove_buttons(callback)
    flow = await _delete_preview(callback.message, flow)
    await callback.message.answer(_pick_text(flow), reply_markup=_voice_keyboard(flow))


@router.callback_query(F.data.regexp(r"^tts:[0-9a-f]+:cancel$"))
async def handle_cancel(callback: CallbackQuery, user_state_manager: UserStateManager) -> None:
    """Drop the clip and end the flow.

    丟掉音檔，結束流程。

    Args:
        callback: the cancel button
            取消按鈕
        user_state_manager: the user state manager
            使用者狀態管理器
    """
    current = _current(callback, user_state_manager)
    if current is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    state, flow, _ = current
    if state.action not in (TTSPhase.PICK, TTSPhase.CONFIRM_STYLE, TTSPhase.PREVIEW):
        await answer_callback(callback, TTS_BUSY_ALERT)
        return
    _discard(flow)
    user_state_manager.clear_state(callback.message.chat.id)
    await answer_callback(callback, "已取消")
    await _remove_buttons(callback)
    await _delete_preview(callback.message, flow)
    await callback.message.answer("✖️ 已取消 AI 語音，卡片沒有變動。")


async def _tell_stale(callback: CallbackQuery, text: str) -> None:
    """Rewrite the pressed message to say its flow is gone; a message that cannot be edited any more is left alone.

    把被按的那則訊息改寫成「流程已經不在了」；已經不能編輯的訊息就不管它。

    The flow already belongs to someone else (or to nobody), so there is nothing to put back when this fails.

    流程已經不是這次的了（或已經沒有流程），改寫失敗也沒有東西要復原。
    """
    try:
        await callback.message.edit_text(text)
    except TelegramAPIError as error:
        logger.debug("AI 語音：改寫過期的訊息失敗（%s）", error)


async def _remove_buttons(callback: CallbackQuery) -> None:
    """Remove the buttons of the pressed message; a message that cannot be edited any more is left alone.

    拿掉被按的那則訊息的按鈕；已經不能編輯的訊息就不管它。
    """
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest as error:
        logger.debug("AI 語音：拿掉按鈕失敗（%s）", error)
