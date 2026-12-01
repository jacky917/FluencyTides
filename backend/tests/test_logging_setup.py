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


@pytest.mark.parametrize(("diagnose", "leaks"), [(False, False), (True, True)], ids=["off", "on-control"])
def test_diagnose_decides_whether_variable_values_reach_the_log(diagnose, leaks):
    """上一個測試的前提：diagnose 開著時，例外發生處的變數（含 bot token 的網址）會進 log；關掉就不會。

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
