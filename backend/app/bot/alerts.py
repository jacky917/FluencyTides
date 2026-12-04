"""Telegram crash alert module.

Telegram 崩潰警報模組。

The Bot API puts the bot token in the URL path, and that URL reaches the logs in three ways. This module closes
two of them:

- httpx's own request log (INFO, one line for every request that gets a response, whatever the status) contains
  the full URL: a filter on the ``httpx`` logger masks the token.
- The text of an httpx status error contains the full URL: a failed send is logged as the status plus the start of
  Telegram's response body (or the exception's text with the token masked), never the exception as is.

The third is a traceback: loguru can print the value of every local variable under it. That one is closed in
``Settings.setup_logging`` (``diagnose=False``), so do not rely on it being safe to log a traceback here
(``logger.exception``) if that setting ever changes.

Bot API 的 bot token 放在網址路徑裡，這個網址有三條路會進 log。本模組擋住其中兩條：

- httpx 自己的請求 log（INFO，每個收到回應的請求一行，不論狀態碼）帶完整網址：在 ``httpx`` logger 上加過濾器遮掉
  token。
- httpx 狀態碼錯誤的訊息帶完整網址：發送失敗時記的是狀態碼加 Telegram 回應內容的開頭（或遮掉 token 的例外訊息），
  不把例外原樣寫進 log。

第三條是 traceback：loguru 可以在下面印出每個區域變數的值。那一條在 ``Settings.setup_logging`` 擋
（``diagnose=False``）；那個設定要是改了，在這裡記 traceback（``logger.exception``）就不安全。
"""

import asyncio
import logging
import re

import httpx

from app.bot.utils.formatting import escape_tg
from app.core.config import settings

logger = logging.getLogger(__name__)

#: A bot token inside a Bot API URL (``/bot<id>:<secret>/``, also under ``/file/``).
#: Bot API 網址裡的 bot token（``/bot<id>:<secret>/``，``/file/`` 底下的也算）。
_BOT_TOKEN_IN_URL = re.compile(r"/bot\d+:[A-Za-z0-9_-]+")
_REDACTED = "/bot<redacted>"

#: How many characters of Telegram's error body go into the log.
#: Telegram 的錯誤回應寫進 log 的字元數上限。
_ERROR_BODY_LIMIT = 300

#: How many characters of the failing request's URL go into the log when the alert cannot be sent.
#: 警報送不出去時，出錯的那個請求的網址寫進 log 的字元數上限。
_REQUEST_URL_LIMIT = 200

#: Alerts being sent in the background. The event loop keeps only weak references to tasks, so a task nobody
#: holds can be garbage-collected before it finishes; each one stays here until it is done.
#: 背景發送中的警報。事件迴圈對 task 只有弱參照，沒有人持有的 task 可能在完成前被回收；每個 task 完成前都留在這裡。
_pending_alerts: set[asyncio.Task[None]] = set()


def redact_bot_token(text: str) -> str:
    """Return the text with any bot token in a Bot API URL masked.

    回傳把 Bot API 網址裡的 bot token 遮掉後的文字。

    Args:
        text: the text that may contain a Bot API URL
            可能含 Bot API 網址的文字

    Returns:
        the text with each ``/bot<id>:<secret>`` replaced by ``/bot<redacted>``
        每個 ``/bot<id>:<secret>`` 都換成 ``/bot<redacted>`` 的文字
    """
    return _BOT_TOKEN_IN_URL.sub(_REDACTED, text)


class _RedactBotToken(logging.Filter):
    """A logging filter that masks bot tokens in a record's message.

    把 log 訊息裡的 bot token 遮掉的過濾器。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Mask the token in the record and keep the record; never raise.

        遮掉這筆紀錄裡的 token，紀錄本身保留；絕不拋錯。

        A filter on a logger runs inside the caller's logging call, so an exception here would propagate into
        whatever httpx request was being logged. A record whose message cannot be built (a format string that does
        not match its arguments) is therefore passed through untouched; the handler reports that problem (the
        project's ``InterceptHandler`` and the built-in handlers both do, without raising).

        logger 上的過濾器是在呼叫端的 log 呼叫裡執行的，這裡拋錯會一路拋進正在被記錄的那個 httpx 請求。所以訊息
        組不出來的紀錄（格式字串和參數對不上）原樣放行，那個問題由 handler 回報（專案的 ``InterceptHandler`` 與內建
        handler 都會回報，而且不拋錯）。

        Args:
            record: the log record, changed in place when it contains a token
                log 紀錄；含 token 時直接改寫

        Returns:
            always ``True``: the record is never dropped
            一律 ``True``：不丟掉任何紀錄
        """
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - 過濾器不能打斷呼叫端；格式錯誤由 handler 的 handleError 回報
            return True
        redacted = redact_bot_token(message)
        if redacted != message:
            record.msg, record.args = redacted, None
        return True


# httpx logs "HTTP Request: POST <url> ..." at INFO on the logger named "httpx"; a filter on that logger runs
# before any handler, whatever the logging setup is (``setup_logging`` replaces handlers, not filters).
# Two things follow from installing it here: it takes effect when this module is first imported, which is before
# the first alert is sent, and this module is the only code that puts the token in an httpx URL; and it applies to
# every httpx request in the process, not only the alert's.
# httpx 在名為 "httpx" 的 logger 以 INFO 記「HTTP Request: POST <網址> …」；加在這個 logger 上的過濾器會在所有
# handler 之前執行，不受 logging 設定方式影響（``setup_logging`` 換的是 handler，不是過濾器）。
# 在這裡安裝有兩個後果：它在本模組第一次被 import 時生效，也就是第一次發警報之前，而用 httpx 帶 token 的只有
# 本模組；它對整個行程所有 httpx 請求都有效，不只警報的。
logging.getLogger("httpx").addFilter(_RedactBotToken())


def spawn_crash_alert(url: str, method: str, error_msg: str) -> None:
    """Send a crash alert in the background, without waiting for it.

    在背景發送崩潰警報，不等它完成。

    The task is held until it finishes, so it cannot be garbage-collected halfway.

    task 在完成前都有人持有，不會做到一半被回收。

    Args:
        url: the URL of the failing request, or where in the background work the error happened
            發生錯誤的請求 URL，或背景工作出錯的位置
        method: the HTTP method, or a label for background work
            HTTP 方法，或背景工作的標記
        error_msg: a short error summary or type
            簡短的錯誤摘要或類型

    Raises:
        RuntimeError: if there is no running event loop
            若沒有執行中的事件迴圈
    """
    task = asyncio.get_running_loop().create_task(send_crash_alert(url=url, method=method, error_msg=error_msg))
    _pending_alerts.add(task)
    task.add_done_callback(_pending_alerts.discard)


async def send_crash_alert(url: str, method: str, error_msg: str) -> None:
    """Send a Telegram crash alert to the administrator.

    發送 Telegram 崩潰警報給管理員。

    Called when an unexpected error (HTTP 500) occurs. Uses a standalone
    httpx client to avoid depending on the possibly-crashed aiogram Bot.
    Does nothing when ``TG_BOT_TOKEN`` or ``TG_ADMIN_CHAT_ID`` is not set; a
    failure to send is logged and never raised.

    當系統發生未預期錯誤 (HTTP 500) 時呼叫。
    使用獨立的 httpx 客戶端，避免依賴可能已經崩潰的 aiogram Bot 實例。
    ``TG_BOT_TOKEN`` 或 ``TG_ADMIN_CHAT_ID`` 未設定時不做任何事；發送失敗只記錄、不往上拋。

    Args:
        url: the URL of the failing request
            發生錯誤的請求 URL
        method: the HTTP method (GET, POST, and so on)
            HTTP 方法 (GET, POST 等)
        error_msg: a short error summary or type
            簡短的錯誤摘要或類型
    """
    bot_token = settings.TG_BOT_TOKEN
    chat_id = settings.TG_ADMIN_CHAT_ID

    if not bot_token or not chat_id:
        logger.debug("TG_BOT_TOKEN 或 TG_ADMIN_CHAT_ID 未設定，略過發送 Telegram 崩潰警報。")
        return

    # error_msg 多半是 repr(exc)（常含 <Response [500]> 這類 <…>）、URL 的查詢字串含 &：
    # 不轉義、不限長度的話，警報常在最需要的時候被 Telegram 拒收（上限 4096 字）
    message = (
        "🚨 <b>HTTP 500</b>\n"
        f"{escape_tg(method, 10)} <code>{escape_tg(url, 300)}</code>\n"
        f"<code>{escape_tg(error_msg, 1000)}</code>\n"
        "詳見伺服器日誌。"
    )

    api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML"
    }

    # Which alert was lost: when it cannot be sent, this log line is the only trace that the admin was not told.
    # Without the query string: the crash itself is logged by path only, and a query can hold search text or ids.
    # 沒送到的是哪一則警報：送不出去時，這行 log 是「管理員沒被通知到」唯一的紀錄。不含查詢字串：崩潰本身的 log
    # 只記路徑，而查詢字串裡可能有搜尋內容或 ID。
    lost = f"chat_id={chat_id}，原本要通知 {method} {url.split('?', 1)[0][:_REQUEST_URL_LIMIT]}"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(api_url, json=payload)
            response.raise_for_status()
            logger.info("已成功發送 Telegram 崩潰警報至管理員 %s", chat_id)
    except httpx.HTTPStatusError as e:
        # The alert must never crash the caller. str(e) holds the full URL (with the token), so log the status
        # and the start of Telegram's response body (it carries Telegram's description) instead.
        # 警報機制本身不應導致系統二次崩潰。str(e) 含完整網址（有 bot token），改記狀態碼與 Telegram 回應內容的
        # 開頭（裡面有 Telegram 的說明）。
        logger.error(
            "發送 Telegram 崩潰警報失敗（%s）：Telegram 回 HTTP %d：%s",
            lost,
            e.response.status_code,
            redact_bot_token(e.response.text[:_ERROR_BODY_LIMIT]),
        )
    except Exception as e:  # noqa: BLE001 - 警報失敗只記錄，不往上拋
        logger.error(
            "發送 Telegram 崩潰警報失敗（%s）：%s: %s", lost, type(e).__name__, redact_bot_token(str(e))
        )
