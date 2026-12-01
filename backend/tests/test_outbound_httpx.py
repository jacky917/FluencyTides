"""httpx 分類器與共用 httpx 設定的測試（outbound_requests_unify 計畫書 §4.4、§4.7）。

Tests for the httpx classifier and the shared httpx client setup.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from app.core.exceptions import FailureKind
from app.infrastructure.outbound.failure import describe_exception, scrub_urls
from app.infrastructure.outbound.http import CONNECT_TIMEOUT, new_async_client
from app.infrastructure.outbound.httpx_errors import classify_httpx, parse_retry_after

URL = "https://api.telegram.org/bot123456789:AAFakeTokenFakeToken/sendMessage?chat=1"


def status_error(status: int, headers: dict[str, str] | None = None) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", URL)
    response = httpx.Response(status, headers=headers, request=request)
    return httpx.HTTPStatusError(f"{status} for url {URL}", request=request, response=response)


@pytest.mark.parametrize(
    ("error", "kind", "may_have_run"),
    [
        (httpx.ConnectError("All connection attempts failed"), FailureKind.UNREACHABLE, False),
        (httpx.ConnectTimeout("timed out"), FailureKind.UNREACHABLE, False),
        (httpx.PoolTimeout("pool"), FailureKind.TIMEOUT, False),
        (httpx.ReadTimeout(""), FailureKind.TIMEOUT, True),
        (httpx.WriteTimeout(""), FailureKind.TIMEOUT, True),
        (httpx.ReadError("connection reset"), FailureKind.UPSTREAM, True),
        (httpx.WriteError("broken pipe"), FailureKind.UPSTREAM, True),
        (httpx.RemoteProtocolError("Server disconnected without sending a response."), FailureKind.UPSTREAM, True),
        (httpx.DecodingError("bad gzip"), FailureKind.UPSTREAM, True),
        (httpx.UnsupportedProtocol("Request URL is missing a protocol."), FailureKind.CONFIG, False),
        (httpx.ProxyError("proxy refused"), FailureKind.CONFIG, False),
        (httpx.TooManyRedirects("too many"), FailureKind.CONFIG, False),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else None,
)
def test_transport_errors(error, kind, may_have_run):
    failure = classify_httpx(error)
    assert (failure.kind, failure.may_have_run, failure.status) == (kind, may_have_run, None)
    assert type(error).__name__ in failure.detail


@pytest.mark.parametrize(
    ("status", "kind", "may_have_run"),
    [
        (302, FailureKind.CONFIG, False),
        (400, FailureKind.REJECTED, False),
        (401, FailureKind.CONFIG, False),
        (403, FailureKind.CONFIG, False),
        (404, FailureKind.CONFIG, False),
        (407, FailureKind.CONFIG, False),
        (408, FailureKind.UPSTREAM, True),
        (409, FailureKind.REJECTED, False),
        (413, FailureKind.REJECTED, False),
        (422, FailureKind.REJECTED, False),
        (429, FailureKind.RATE_LIMITED, False),
        (500, FailureKind.UPSTREAM, True),
        (502, FailureKind.UPSTREAM, True),
        (503, FailureKind.UPSTREAM, True),
        (504, FailureKind.UPSTREAM, True),
    ],
)
def test_status_errors(status, kind, may_have_run):
    failure = classify_httpx(status_error(status))
    assert (failure.kind, failure.may_have_run, failure.status) == (kind, may_have_run, status)
    assert failure.detail.startswith(f"HTTP {status}")


def test_status_error_detail_never_holds_the_url():
    """httpx 狀態碼錯誤的文字含完整網址（可能有 token）：說明裡只留狀態碼。"""
    failure = classify_httpx(status_error(401))
    assert "AAFakeToken" not in failure.detail and "telegram" not in failure.detail


@pytest.mark.parametrize("status", [429, 503])
def test_retry_after_is_read_from_the_response(status):
    assert classify_httpx(status_error(status, {"Retry-After": "7"})).retry_after == 7.0
    assert classify_httpx(status_error(status)).retry_after is None


def test_things_that_are_not_httpx_errors_are_left_alone():
    assert classify_httpx(KeyError("bug")) is None
    assert classify_httpx(TimeoutError()) is None
    assert classify_httpx(httpx.InvalidURL("bad")) is None


def test_parse_retry_after():
    assert parse_retry_after(None) is None and parse_retry_after("") is None
    assert parse_retry_after("12") == 12.0 and parse_retry_after("1.5") == 1.5
    assert parse_retry_after("-3") == 0.0
    assert parse_retry_after("soon") is None
    later = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=30), usegmt=True)
    assert 25 < parse_retry_after(later) <= 30
    earlier = format_datetime(datetime.now(timezone.utc) - timedelta(seconds=30), usegmt=True)
    assert parse_retry_after(earlier) == 0.0


def test_scrub_urls_keeps_only_the_host():
    assert scrub_urls(f"cannot send to {URL} now") == "cannot send to https://api.telegram.org/… now"
    assert scrub_urls("http://anki:8765 refused") == "http://anki:8765 refused"
    assert scrub_urls("no url here") == "no url here"


def test_describe_exception():
    assert describe_exception(httpx.ReadTimeout("")) == "ReadTimeout"
    assert describe_exception(RuntimeError(f"failed for {URL}")) == "RuntimeError: failed for https://api.telegram.org/…"
    assert len(describe_exception(RuntimeError("x" * 1000))) == len("RuntimeError: ") + 300


def test_shared_client_does_not_retry_and_connects_fast():
    """傳輸層不重試（重試只在 call 做）；連線逾時單獨設短的。"""

    async def scenario():
        client = new_async_client(timeout=30.0, headers={"X-Test": "1"})
        try:
            pool = client._transport._pool
            return client.timeout, pool._retries, pool._max_keepalive_connections, client.headers["x-test"]
        finally:
            await client.aclose()

    timeout, retries, keepalive, header = asyncio.run(scenario())
    assert (timeout.connect, timeout.read, timeout.write, timeout.pool) == (CONNECT_TIMEOUT, 30.0, 30.0, 30.0)
    assert retries == 0 and keepalive == 20 and header == "1"


def test_shared_client_can_refuse_to_reuse_connections():
    async def scenario():
        client = new_async_client(timeout=30.0, reuse_connections=False)
        try:
            return client._transport._pool._max_keepalive_connections
        finally:
            await client.aclose()

    assert asyncio.run(scenario()) == 0
