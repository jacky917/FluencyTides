"""Tests that the logging setup keeps secrets out of the logs.

日誌設定不把機密寫進 log 的測試。
"""

import logging
from unittest import mock

import pytest
from loguru import logger as loguru_logger

from app.core.config import settings


def test_log_sinks_do_not_print_variable_values():
    """每個 sink 都要 diagnose=False：loguru 預設會在 traceback 下印出變數的值，其中有 bot token 與 API 金鑰。"""
    logger_class = type(loguru_logger)
    # 只看 setup_logging 怎麼加 sink，不讓它真的改掉這個測試行程的 logging（換 handler、關掉 propagate）
    with (
        mock.patch.object(logger_class, "remove"),
        mock.patch.object(logger_class, "add") as add,
        mock.patch.object(logger_class, "info"),
        mock.patch.object(logging, "basicConfig"),
        mock.patch.dict(logging.root.manager.loggerDict, clear=True),
    ):
        settings.setup_logging()

    assert add.call_args_list, "至少要加一個 sink，這個測試才有東西可看"
    for call in add.call_args_list:
        assert call.kwargs.get("diagnose") is False, call


def test_intercept_handler_does_not_raise_into_the_code_that_logged():
    """log 的格式字串和參數對不上時，handler 照標準做法回報（handleError），不能把錯誤拋回呼叫 log 的程式。

    這個 handler 接在每一個 logger 上（含 httpx）：它拋錯的話，一行寫壞的 log 就會讓那個請求失敗。
    """
    logger_class = type(loguru_logger)
    with (
        mock.patch.object(logger_class, "remove"),
        mock.patch.object(logger_class, "add"),
        mock.patch.object(logger_class, "info"),
        mock.patch.object(logging, "basicConfig") as basic_config,
        mock.patch.dict(logging.root.manager.loggerDict, clear=True),
    ):
        settings.setup_logging()
    [handler] = basic_config.call_args.kwargs["handlers"]

    broken = logging.LogRecord("httpx", logging.INFO, __file__, 1, "HTTP Request: %d %d", ("only-one",), None)
    with mock.patch.object(handler, "handleError") as handle_error, mock.patch.object(logger_class, "opt") as opt:
        handler.handle(broken)

    handle_error.assert_called_once_with(broken)
    opt.assert_not_called()


@pytest.mark.parametrize(("diagnose", "leaks"), [(False, False), (True, True)], ids=["off", "on-control"])
def test_diagnose_decides_whether_variable_values_reach_the_log(diagnose, leaks):
    """``test_log_sinks_do_not_print_variable_values`` 的前提：diagnose 開著時，例外發生處的變數（含 bot token 的網址）會進 log；關掉就不會。

    ``on-control`` 是對照組：它證明這個測試看得到洩漏，loguru 日後改了行為也看得出來。
    """

    def request(url: str) -> None:
        raise TimeoutError("read timeout")

    lines: list[str] = []
    sink = loguru_logger.add(lines.append, format="{message}", diagnose=diagnose)
    try:
        try:
            url = "https://api.telegram.org/bot123456789:AAFakeTokenFakeToken/sendMessage"
            request(url)
        except TimeoutError:
            loguru_logger.opt(exception=True).error("Telegram 請求失敗")
    finally:
        loguru_logger.remove(sink)

    logged = "".join(str(line) for line in lines)
    assert "TimeoutError" in logged, "traceback 要在"
    assert ("AAFakeToken" in logged) is leaks
