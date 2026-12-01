"""google-genai 分類器的測試（outbound_requests_unify 計畫書 §4.4）。

Tests for the google-genai classifier.
"""

from types import SimpleNamespace

import aiohttp
import httpx
import pytest
from google.genai import errors

from app.core.exceptions import FailureKind
from app.infrastructure.llm.genai_errors import ERROR_MESSAGE_LIMIT, api_error_summary, classify_genai

_KEY = SimpleNamespace(host="generativelanguage.googleapis.com", port=443, ssl=True)


def _api_error(cls, code: int, status: str, message: str = "msg", details: list | None = None):
    return cls(code, {"error": {"code": code, "status": status, "message": message, "details": details or []}})


@pytest.mark.parametrize(
    ("error", "kind", "may_have_run"),
    [
        (_api_error(errors.ServerError, 500, "INTERNAL"), FailureKind.UPSTREAM, True),
        (_api_error(errors.ServerError, 503, "UNAVAILABLE"), FailureKind.UPSTREAM, True),
        # 429 一律當額度用完：秒級的退避撐不過配額窗口，不重試
        (_api_error(errors.ClientError, 429, "RESOURCE_EXHAUSTED"), FailureKind.QUOTA, False),
        (_api_error(errors.ClientError, 400, "INVALID_ARGUMENT"), FailureKind.REJECTED, False),
        (_api_error(errors.ClientError, 401, "UNAUTHENTICATED"), FailureKind.CONFIG, False),
        (_api_error(errors.ClientError, 403, "PERMISSION_DENIED"), FailureKind.CONFIG, False),
        (_api_error(errors.ClientError, 404, "NOT_FOUND"), FailureKind.CONFIG, False),
        (_api_error(errors.ClientError, 409, "ABORTED"), FailureKind.REJECTED, False),
    ],
    ids=["500", "503", "429", "400", "401", "403", "404", "409"],
)
def test_api_errors(error, kind, may_have_run):
    failure = classify_genai(error)
    assert (failure.kind, failure.may_have_run, failure.status) == (kind, may_have_run, error.code)
    assert failure.detail.startswith(f"{error.code} {error.status}: msg")


@pytest.mark.parametrize("reason", ["API_KEY_INVALID", "API_KEY_EXPIRED"])
def test_a_bad_key_reported_as_400_is_a_settings_problem(reason):
    error = _api_error(
        errors.ClientError, 400, "INVALID_ARGUMENT",
        details=[{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}],
    )
    failure = classify_genai(error)
    assert failure.kind is FailureKind.CONFIG and "LLM_API_KEY 無效或已過期" in failure.detail


@pytest.mark.parametrize(
    ("error", "kind", "may_have_run"),
    [
        # aiohttp（正式環境 SDK 走這裡）
        (aiohttp.ClientConnectorError(_KEY, OSError("refused")), FailureKind.UNREACHABLE, False),
        (aiohttp.ServerDisconnectedError(), FailureKind.UPSTREAM, True),
        (aiohttp.ClientOSError(), FailureKind.UPSTREAM, True),
        (aiohttp.ClientPayloadError("body cut"), FailureKind.UPSTREAM, True),
        (aiohttp.ServerTimeoutError(), FailureKind.TIMEOUT, True),
        # 同屬連線類，但是確定性的：設定問題
        (aiohttp.ClientProxyConnectionError(_KEY, OSError("proxy refused")), FailureKind.CONFIG, False),
        (aiohttp.ClientSSLError(_KEY, OSError("certificate verify failed")), FailureKind.CONFIG, False),
        (aiohttp.ServerFingerprintMismatch(b"a", b"b", "host", 443), FailureKind.CONFIG, False),
        # 內建
        (TimeoutError(), FailureKind.TIMEOUT, True),
        (ConnectionRefusedError("refused"), FailureKind.UNREACHABLE, False),
        (ConnectionResetError("reset"), FailureKind.UPSTREAM, True),
        # httpx（沒裝 aiohttp 時 SDK 走這裡）
        (httpx.ConnectError("boom"), FailureKind.UNREACHABLE, False),
        (httpx.ReadTimeout("slow"), FailureKind.TIMEOUT, True),
        (httpx.RemoteProtocolError("peer closed"), FailureKind.UPSTREAM, True),
        (httpx.UnsupportedProtocol("ftp://"), FailureKind.CONFIG, False),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, BaseException) else None,
)
def test_transport_errors(error, kind, may_have_run):
    failure = classify_genai(error)
    assert (failure.kind, failure.may_have_run) == (kind, may_have_run)
    assert type(error).__name__ in failure.detail


def test_things_that_are_not_request_errors_are_left_alone():
    assert classify_genai(KeyError("candidates")) is None
    assert classify_genai(ValueError()) is None


def test_summary_excludes_details_and_is_bounded():
    """details 不進說明（腳本以子字串分級）；代理回整頁 HTML 時截斷；缺欄位不印 None。"""
    poisoned = _api_error(
        errors.ClientError, 400, "INVALID_ARGUMENT", message="bad request",
        details=[{"reason": "PROHIBITED_CONTENT", "quota": "429 Quota"}],
    )
    assert api_error_summary(poisoned) == "400 INVALID_ARGUMENT: bad request"
    long = errors.ClientError(400, {"error": {"code": 400, "message": "x" * 5000}})
    summary = api_error_summary(long)
    assert summary == f"400 UNKNOWN: {'x' * ERROR_MESSAGE_LIMIT}" and "None" not in summary
