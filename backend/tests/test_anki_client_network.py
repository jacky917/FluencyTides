"""AnkiConnect 客戶端的網路層：重試、重送安不安全、各拋什麼錯（outbound_requests_unify 計畫書 §4.6、§5）。

Tests for the transport-level behaviour of the AnkiConnect client.
"""

import asyncio
import re
from pathlib import Path
from unittest import mock

import httpx
import pytest

from app.core.exceptions import FailureKind
from app.infrastructure.anki import client as client_module
from app.infrastructure.anki.client import AnkiActionError, AnkiClient, AnkiConnectError, AnkiConnectTimeoutError
from app.infrastructure.anki.resend import (
    KNOWN_ACTIONS,
    ONCE_ONLY_ACTIONS,
    READ_ACTIONS,
    REPEATABLE_ACTIONS,
    safe_to_resend,
)
from app.infrastructure.outbound.http import CONNECT_TIMEOUT


def _ok(result: object = None) -> httpx.Response:
    return httpx.Response(200, json={"result": result, "error": None})


class Server:
    """假的 AnkiConnect：依序回 ``outcomes``（回應，或要拋的傳輸例外）；記下每個請求的動作與逾時設定。"""

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.actions: list[str] = []
        self.timeouts: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        import json

        self.actions.append(json.loads(request.content)["action"])
        self.timeouts.append(request.extensions["timeout"])
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _anki(pooled: Server | None = None, fresh: Server | None = None) -> AnkiClient:
    """真的 AnkiClient，兩個 httpx 客戶端各接一個假的伺服器（看得出請求走哪一個）。"""
    anki = AnkiClient(url="http://anki.test", api_key="k")
    anki._client = httpx.AsyncClient(transport=httpx.MockTransport(pooled or Server()))
    anki._fresh_client = httpx.AsyncClient(transport=httpx.MockTransport(fresh or Server()))
    return anki


@pytest.fixture
def sleeps():
    with mock.patch("asyncio.sleep", new=mock.AsyncMock()) as fake:
        yield fake


def _waited(sleeps) -> list[float]:
    return [call.args[0] for call in sleeps.await_args_list]


def _invoke(anki: AnkiClient, action: str, **params):
    return asyncio.run(anki._invoke(action, **params))


# ----------------------------------------------------------------------
# 客戶端的設定
# ----------------------------------------------------------------------


def test_transport_does_not_retry_and_unsafe_actions_get_new_connections():
    """傳輸層不重試（重試只在共用呼叫層）；不能重送的動作用不重用連線的客戶端。"""
    anki = AnkiClient(url="http://anki.test")
    pooled, fresh = anki._client._transport._pool, anki._fresh_client._transport._pool
    assert (pooled._retries, fresh._retries) == (0, 0)
    assert pooled._max_keepalive_connections > 0 and fresh._max_keepalive_connections == 0
    asyncio.run(anki.close())


def test_close_closes_both_clients():
    anki = AnkiClient(url="http://anki.test")
    asyncio.run(anki.close())
    assert anki._client.is_closed and anki._fresh_client.is_closed


def test_connect_timeout_is_short_and_response_timeout_is_per_request(sleeps):
    """主機不通要幾秒內知道（連線逾時 5 秒）；等回應的時間照各請求的設定（sync 是 60 秒）。"""
    server = Server(_ok(6), _ok(None))
    anki = _anki(pooled=server)
    _invoke(anki, "version")
    asyncio.run(anki._invoke("sync", _timeout=60.0))
    assert [(t["connect"], t["read"]) for t in server.timeouts] == [(CONNECT_TIMEOUT, 30.0), (CONNECT_TIMEOUT, 60.0)]


# ----------------------------------------------------------------------
# 重送安不安全
# ----------------------------------------------------------------------


def test_every_action_the_client_sends_is_classified():
    """客戶端送出的每個動作都要列在表裡；沒列的會被當成不能重送，等於默默改變行為。"""
    source = Path(client_module.__file__).read_text(encoding="utf-8")
    sent = set(re.findall(r'_invoke\(\s*"(\w+)"', source))
    assert sent, "應該找得到 _invoke(\"…\") 的呼叫"
    assert sent - KNOWN_ACTIONS == set()


def test_action_groups_do_not_overlap():
    assert not (READ_ACTIONS & REPEATABLE_ACTIONS)
    assert not ((READ_ACTIONS | REPEATABLE_ACTIONS) & ONCE_ONLY_ACTIONS)


@pytest.mark.parametrize(
    ("action", "params", "safe"),
    [
        ("findNotes", {"query": "deck:*"}, True),
        ("updateNoteFields", {"note": {}}, True),
        ("sync", {}, True),
        ("addNote", {"note": {}}, False),
        ("createModel", {}, False),
        ("somethingNew", {}, False),
        # storeMediaFile：會蓋掉同名檔案才算可重複
        ("storeMediaFile", {"filename": "a.mp3", "deleteExisting": True}, True),
        ("storeMediaFile", {"filename": "a.mp3"}, True),
        ("storeMediaFile", {"filename": "a.mp3", "deleteExisting": False}, False),
        # multi：每個子動作都安全才安全
        ("multi", {"actions": [{"action": "deckNames"}, {"action": "findCards", "params": {"query": "x"}}]}, True),
        ("multi", {"actions": [{"action": "deckNames"}, {"action": "addNote", "params": {}}]}, False),
        ("multi", {"actions": [{"action": "multi", "params": {"actions": [{"action": "deckNames"}]}}]}, False),
        ("multi", {"actions": []}, False),
        ("multi", {"actions": "deckNames"}, False),
        ("multi", {}, False),
    ],
)
def test_safe_to_resend(action, params, safe):
    assert safe_to_resend(action, params) is safe


def test_safe_actions_use_the_pooled_client_and_unsafe_ones_a_fresh_connection(sleeps):
    pooled, fresh = Server(_ok(["Default"])), Server(_ok(123))
    anki = _anki(pooled, fresh)
    assert _invoke(anki, "deckNames") == ["Default"]
    assert _invoke(anki, "addNote", note={}) == 123
    assert (pooled.actions, fresh.actions) == (["deckNames"], ["addNote"])


# ----------------------------------------------------------------------
# 重試與錯誤
# ----------------------------------------------------------------------


@pytest.mark.parametrize("action", ["findNotes", "addNote"], ids=["safe", "unsafe"])
def test_unreachable_is_retried_whatever_the_action(sleeps, action):
    """連不上＝請求沒送到：任何動作都可以再送。"""
    server = Server(httpx.ConnectError("refused"), httpx.ConnectTimeout("timed out"), _ok(1))
    anki = _anki(pooled=server, fresh=server)
    assert _invoke(anki, action) == 1
    assert len(server.actions) == 3 and _waited(sleeps) == [0.5, 1.0]


def test_unreachable_three_times_says_to_check_anki(sleeps):
    server = Server(*[httpx.ConnectError("All connection attempts failed")] * 3)
    with pytest.raises(AnkiConnectError) as raised:
        _invoke(_anki(pooled=server), "version")
    error = raised.value
    assert len(server.actions) == 3
    assert (error.error_code, error.kind, error.retryable) == ("ANKI_UNREACHABLE", FailureKind.UNREACHABLE, True)
    assert "http://anki.test" in error.message and "請確認 Anki 已啟動" in error.message
    assert not isinstance(error, (AnkiConnectTimeoutError, AnkiActionError))


@pytest.mark.parametrize(
    "broken",
    [httpx.ReadError("connection reset"), httpx.RemoteProtocolError("Server disconnected"), httpx.Response(502)],
    ids=["read-error", "disconnected", "502"],
)
def test_break_after_sending_is_retried_for_a_safe_action(sleeps, broken):
    server = Server(broken, _ok([1, 2]))
    assert _invoke(_anki(pooled=server), "findNotes", query="x") == [1, 2]
    assert len(server.actions) == 2


@pytest.mark.parametrize(
    "broken",
    [
        httpx.ReadError("connection reset"),
        httpx.RemoteProtocolError("Server disconnected"),
        httpx.ReadTimeout("slow"),
        httpx.Response(502),
    ],
    ids=["read-error", "disconnected", "timeout", "502"],
)
def test_break_after_sending_is_not_resent_for_an_unsafe_action(sleeps, broken):
    """addNote 送出後中斷：Anki 可能已經建好卡。不重送，說清楚結果不確定。"""
    server = Server(broken, _ok(999))
    with pytest.raises(AnkiConnectError) as raised:
        _invoke(_anki(fresh=server), "addNote", note={})
    error = raised.value
    assert server.actions == ["addNote"] and _waited(sleeps) == []
    assert (error.error_code, error.retryable) == ("ANKI_OUTCOME_UNKNOWN", False)
    assert "addNote" in error.message and "不確定有沒有執行" in error.message
    assert not isinstance(error, (AnkiConnectTimeoutError, AnkiActionError))


def test_timeout_is_not_retried_for_a_safe_action(sleeps):
    """等不到回應多半是 Anki 忙碌或卡在對話框：再送一次只會再等滿一輪。"""
    server = Server(httpx.ReadTimeout("slow"), _ok(1))
    with pytest.raises(AnkiConnectTimeoutError) as raised:
        asyncio.run(_anki(pooled=server)._invoke("sync", _timeout=60.0))
    assert server.actions == ["sync"]
    assert raised.value.error_code == "ANKI_TIMEOUT"
    assert raised.value.message == "AnkiConnect 請求超時（60秒），action: sync"


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "ANKI_CONFIG"), (403, "ANKI_CONFIG"), (404, "ANKI_CONFIG"), (302, "ANKI_CONFIG"), (413, "ANKI_REJECTED")],
)
def test_http_errors_that_will_not_get_better(sleeps, status, code):
    """Cloudflare Access 憑證沒過（403、被轉去登入頁）是設定問題；其他 4xx 是這個請求被拒。都不重試。"""
    server = Server(httpx.Response(status))
    with pytest.raises(AnkiConnectError) as raised:
        _invoke(_anki(pooled=server), "version")
    assert len(server.actions) == 1 and raised.value.error_code == code
    if code == "ANKI_CONFIG":
        assert "Cloudflare Access" in raised.value.message


def test_server_error_three_times_is_upstream(sleeps):
    server = Server(*[httpx.Response(502)] * 3)
    with pytest.raises(AnkiConnectError) as raised:
        _invoke(_anki(pooled=server), "version")
    assert len(server.actions) == 3 and raised.value.error_code == "ANKI_UPSTREAM"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>Sign in</html>"),
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(200, json={"unexpected": True, "result": [], "error": 5}),
    ],
    ids=["html", "not-an-object", "wrong-shape"],
)
def test_a_reply_that_is_not_ankiconnects_json_is_upstream(sleeps, response):
    """代理或 Cloudflare 回了自己的頁面：以前解析錯誤原樣漏出去變成 500。"""
    with pytest.raises(AnkiConnectError) as raised:
        _invoke(_anki(pooled=Server(response)), "version")
    assert raised.value.error_code == "ANKI_UPSTREAM" and "無法解讀" in raised.value.message


def test_action_error_is_rejected_and_not_retried(sleeps):
    server = Server(httpx.Response(200, json={"result": None, "error": "cannot create note because it is a duplicate"}))
    with pytest.raises(AnkiActionError) as raised:
        _invoke(_anki(fresh=server), "addNote", note={})
    assert server.actions == ["addNote"]
    assert (raised.value.error_code, raised.value.retryable) == ("ANKI_REJECTED", False)


def test_sync_issue_is_still_recognised_through_the_real_request(sleeps):
    server = Server(httpx.Response(200, json={"result": None, "error": "Sync status 2 not one of [0, 1]"}))
    with pytest.raises(AnkiActionError) as raised:
        _invoke(_anki(pooled=server), "sync")
    assert raised.value.sync_issue == "full_sync"


def test_multi_follows_its_sub_actions(sleeps):
    reads = [{"action": "deckNames"}, {"action": "modelNames"}]
    writes = [{"action": "deckNames"}, {"action": "addNote", "params": {"note": {}}}]
    replies = httpx.Response(200, json={"result": [{"result": [], "error": None}] * 2, "error": None})

    pooled = Server(httpx.ReadError("reset"), replies)
    anki = _anki(pooled=pooled)
    asyncio.run(anki.multi(reads))
    assert pooled.actions == ["multi", "multi"], "全是讀取：中斷後重送"

    fresh = Server(httpx.ReadError("reset"), replies)
    anki = _anki(fresh=fresh)
    with pytest.raises(AnkiConnectError) as raised:
        asyncio.run(anki.multi(writes))
    assert fresh.actions == ["multi"] and raised.value.error_code == "ANKI_OUTCOME_UNKNOWN"
