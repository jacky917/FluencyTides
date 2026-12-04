"""Audio messages the bot sends only to be listened to once, and taken back afterwards.

機器人傳出、只給人聽一次的音檔訊息，聽完就撤回。

Telegram plays the audio messages of a chat one after another, so an old clip left in the chat plays along with the
next one. Each chat has at most one such preview; it is taken back (deleted) when:

- the flow that sent it is done with it (saved, voice changed, cancelled), see :meth:`AudioPreviews.discard`;
- the person does anything else in the bot (a new link, a recording, another menu), see :class:`PreviewWithdrawMiddleware`;
- a new preview replaces it, or it has been in the chat for :func:`preview_seconds`;
- the backend shuts down (the flows live in memory and end with it).

Telegram 會把聊天室裡的音檔訊息接著播，留在聊天室的舊試聽就會跟著下一個一起播。每個聊天室最多只有一則這種試聽，
以下情況會撤回（刪掉）它：

- 傳它的流程用完了（存進卡片、換角色、取消），見 ``AudioPreviews.discard``；
- 使用者在機器人做了別的事（新的連結、錄音、其他選單），見 ``PreviewWithdrawMiddleware``；
- 有新的試聽取代它，或它已經在聊天室裡 ``preview_seconds`` 秒；
- 後端關閉（流程只在記憶體裡，跟著一起結束）。

The timer lives in memory like the user states (a single process, see ``bot/dispatcher.py``).

計時器和使用者狀態一樣只在記憶體裡（單一 process，見 ``bot/dispatcher.py``）。
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from aiogram import BaseMiddleware, Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, TelegramObject, Update

from app.core.config import settings

logger = logging.getLogger(__name__)

#: The longest a preview stays in the chat, in minutes.
#: 試聽最多留在聊天室幾分鐘。
PREVIEW_MAX_MINUTES = 10

#: Why a preview was taken back; passed to the flow's ``on_withdrawn`` so it can tell the person.
#: 試聽被撤回的原因；傳給流程的 ``on_withdrawn``，讓它告訴使用者。
TIMEOUT = "timeout"
OTHER_ACTION = "other_action"
SHUTDOWN = "shutdown"

#: Awaited after the preview is deleted because of a timeout, another action or a shutdown (not after
#: :meth:`AudioPreviews.discard`), with the reason.
#: 試聽因為逾時、別的操作或關閉而刪掉之後呼叫（``AudioPreviews.discard`` 不會呼叫），帶上原因。
OnWithdrawn = Callable[[str], Awaitable[None]]


def preview_seconds() -> float:
    """Return how long a preview stays in the chat: 10 minutes, or less when the flow states expire sooner.

    回傳試聽留在聊天室多久：10 分鐘；流程狀態更早過期時就更短。

    Returns:
        the number of seconds
        秒數
    """
    return 60 * min(PREVIEW_MAX_MINUTES, settings.TG_STATE_EXPIRE_MINUTES)


@dataclass
class _Preview:
    """One chat's preview: the message, its timer and what to call when it is taken back.

    一個聊天室的試聽：訊息、計時器，以及撤回時要呼叫的函式。
    """

    bot: Bot
    message_id: int
    timer: asyncio.Task[None] | None
    on_withdrawn: OnWithdrawn | None
    #: The callback-data prefix of the flow's own buttons, which do not count as "something else".
    #: 流程自己按鈕的 callback data 前綴；按這些不算「做了別的事」。
    own_prefix: str


class AudioPreviews:
    """The preview of each chat, with its timer (a process-wide singleton: :data:`audio_previews`).

    每個聊天室的試聽與它的計時器（整個 process 共用一個：``audio_previews``）。
    """

    def __init__(self) -> None:
        """Create an empty registry.

        建立空的登記表。
        """
        self._previews: dict[int, _Preview] = {}

    def message_id(self, chat_id: int) -> int | None:
        """Return the chat's preview message, or ``None`` when there is none.

        回傳聊天室目前的試聽訊息；沒有時回傳 ``None``。
        """
        preview = self._previews.get(chat_id)
        return preview.message_id if preview else None

    async def track(
        self,
        bot: Bot,
        chat_id: int,
        message_id: int,
        *,
        own_prefix: str,
        on_withdrawn: OnWithdrawn | None = None,
        seconds: float | None = None,
    ) -> None:
        """Register a preview that was just sent; the chat's previous preview is taken back first.

        登記剛傳出的試聽；聊天室原本的試聽先撤回。

        Args:
            bot: the bot that sent it
                傳出它的機器人
            chat_id: the chat
                聊天室
            message_id: the preview message
                試聽訊息
            own_prefix: the callback-data prefix of the flow's buttons (for example ``tts:3f2a:``); pressing them
                does not take the preview back
                流程按鈕的 callback data 前綴（例如 ``tts:3f2a:``）；按這些按鈕不會撤回試聽
            on_withdrawn: awaited with the reason after a timeout, another action or a shutdown took it back
                逾時、別的操作或關閉撤回它之後，帶上原因呼叫
            seconds: how long it may stay; ``None`` means :func:`preview_seconds`
                可以留多久；``None`` 代表 ``preview_seconds``
        """
        await self.withdraw(chat_id, OTHER_ACTION)
        delay = preview_seconds() if seconds is None else seconds
        timer = asyncio.create_task(self._expire(chat_id, message_id, delay), name=f"audio-preview-{chat_id}")
        self._previews[chat_id] = _Preview(bot, message_id, timer, on_withdrawn, own_prefix)

    async def discard(self, bot: Bot, chat_id: int, message_id: int | None) -> None:
        """Delete a preview the flow is done with, without calling its ``on_withdrawn``.

        刪掉流程用完的試聽，不呼叫它的 ``on_withdrawn``。

        ``message_id`` is the flow's own record of its preview; it is deleted even when the registry no longer knows
        it (a restart, or another preview took its place). A message that is already gone is left alone.

        ``message_id`` 是流程自己記的試聽；即使登記表已經不認得它（重新啟動過、或被別的試聽取代）也照樣刪。已經不在的
        訊息就不管它。

        Args:
            bot: the bot
                機器人
            chat_id: the chat
                聊天室
            message_id: the preview message, or ``None`` when the flow has none
                試聽訊息；流程沒有試聽時為 ``None``
        """
        if message_id is None:
            return
        preview = self._previews.get(chat_id)
        if preview is not None and preview.message_id == message_id:
            self._forget(chat_id)
        await _delete(bot, chat_id, message_id)

    async def withdraw(self, chat_id: int, reason: str) -> bool:
        """Take the chat's preview back now, then call its ``on_withdrawn`` with ``reason``.

        立刻撤回聊天室的試聽，再帶 ``reason`` 呼叫它的 ``on_withdrawn``。

        An error in ``on_withdrawn`` is logged, not raised: whatever the person did next must still run.

        ``on_withdrawn`` 出錯只記 log、不往外拋：使用者接著做的事還是要照常執行。

        Args:
            chat_id: the chat
                聊天室
            reason: :data:`TIMEOUT`, :data:`OTHER_ACTION` or :data:`SHUTDOWN`
                ``TIMEOUT``、``OTHER_ACTION`` 或 ``SHUTDOWN``

        Returns:
            whether there was a preview to take back
            是否有試聽被撤回
        """
        preview = self._forget(chat_id)
        if preview is None:
            return False
        await _delete(preview.bot, chat_id, preview.message_id)
        if preview.on_withdrawn is not None:
            try:
                await preview.on_withdrawn(reason)
            except Exception:
                logger.exception("試聽撤回後的處理失敗（chat %d，原因 %s）", chat_id, reason)
        return True

    def owns(self, chat_id: int, callback_data: str) -> bool:
        """Whether a button press belongs to the flow of the chat's preview.

        按下的按鈕是否屬於聊天室試聽的那個流程。
        """
        preview = self._previews.get(chat_id)
        return preview is not None and callback_data.startswith(preview.own_prefix)

    async def shutdown(self) -> None:
        """Take every preview back (the flows end with the process).

        撤回所有試聽（流程跟著 process 一起結束）。
        """
        for chat_id in list(self._previews):
            await self.withdraw(chat_id, SHUTDOWN)

    def _forget(self, chat_id: int) -> _Preview | None:
        """Remove the chat's preview from the registry and stop its timer (unless that timer is the caller).

        從登記表拿掉聊天室的試聽，停掉它的計時器（呼叫者就是那個計時器時除外）。
        """
        preview = self._previews.pop(chat_id, None)
        if preview is not None and preview.timer is not None and preview.timer is not asyncio.current_task():
            preview.timer.cancel()
        return preview

    async def _expire(self, chat_id: int, message_id: int, delay: float) -> None:
        """Wait ``delay`` seconds, then take the preview back if it is still the chat's preview.

        等 ``delay`` 秒；那時它還是聊天室的試聽就撤回。
        """
        await asyncio.sleep(delay)
        if self.message_id(chat_id) == message_id:
            await self.withdraw(chat_id, TIMEOUT)


async def _delete(bot: Bot, chat_id: int, message_id: int) -> None:
    """Delete a message; one that is already gone, too old or otherwise refused is only logged.

    刪掉一則訊息；已經不在、太舊或其他原因被拒時只記 log。
    """
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except TelegramAPIError as error:
        logger.debug("刪不掉試聽訊息（chat %d，message %d）：%s", chat_id, message_id, error)


#: The process-wide registry.
#: 整個 process 共用的登記表。
audio_previews = AudioPreviews()


class PreviewWithdrawMiddleware(BaseMiddleware):
    """Take the chat's preview back as soon as the person does anything else in the bot.

    使用者在機器人做了別的事時，立刻撤回聊天室的試聽。

    Runs on every update before its handler; pressing the preview flow's own buttons does not count.

    在每個 update 的 handler 之前執行；按試聽流程自己的按鈕不算。
    """

    def __init__(self, previews: AudioPreviews | None = None) -> None:
        """Create the middleware.

        建立中介層。

        Args:
            previews: the registry; ``None`` means :data:`audio_previews`
                登記表；``None`` 代表 ``audio_previews``
        """
        self._previews = previews or audio_previews

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        """Take the preview back unless the update is one of the flow's own buttons, then run the handler.

        除非 update 是流程自己的按鈕，否則先撤回試聽，再執行 handler。
        """
        chat = data.get("event_chat")
        if chat is not None and self._previews.message_id(chat.id) is not None:
            callback = event.callback_query if isinstance(event, Update) else None
            if not (isinstance(callback, CallbackQuery) and self._previews.owns(chat.id, callback.data or "")):
                await self._previews.withdraw(chat.id, OTHER_ACTION)
        return await handler(event, data)
