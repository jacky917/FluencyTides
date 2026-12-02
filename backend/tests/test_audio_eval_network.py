"""Whisper 的網路層：重試、逾時、各拋什麼錯（outbound_requests_unify 計畫書 §4.9、§5）。

Tests for the transport-level behaviour of the Whisper client, the one model the backend still calls itself.

直接聽音檔的評分器（Gemini 原生、OpenAI、中轉站）與轉檔都在 LLM 服務那邊，它們的網路層測試也在那邊
（``llm-service/llm_service/tests/test_audio_senders.py``、``test_audio_api.py``）；後端把錄音交給服務的那一段見
``test_remote_listen_evaluator.py``。
"""

import asyncio
from unittest import mock

import httpx
import pytest
from openai import AsyncOpenAI

from app.core.exceptions import FailureKind, LLMServiceError, STTServiceError
from app.infrastructure.audio_evaluator.requests import unusable_result
from app.infrastructure.stt.whisper_client import WhisperClient


class Server:
    """假的端點：依序回 ``outcomes``（回應，或要拋的傳輸例外）；``requests`` 記收到幾個請求。"""

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.requests = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _error(status: int, code: str | None = None, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": "nope", "code": code}}, headers=headers)


def _mock_openai(server: Server) -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key="k", base_url="http://eval.test/v1", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(server)),
    )


@pytest.fixture
def sleeps():
    with mock.patch("asyncio.sleep", new=mock.AsyncMock()) as fake:
        yield fake


# ----------------------------------------------------------------------
# Whisper
# ----------------------------------------------------------------------


def _whisper(server: Server) -> WhisperClient:
    client = WhisperClient(server_url="http://stt.test/v1", model="whisper-x")
    assert client._client.max_retries == 0, "SDK 自己的重試要關掉"
    client._client = _mock_openai(server)
    return client


def _transcribe(client: WhisperClient) -> str:
    return asyncio.run(client.transcribe(b"audio", "a.ogg", "ja-JP"))


def test_whisper_succeeds_after_one_transient_failure(sleeps):
    server = Server(httpx.ConnectError("refused"), httpx.Response(200, json={"text": "こんにちは"}))
    assert _transcribe(_whisper(server)) == "こんにちは" and server.requests == 2


@pytest.mark.parametrize(
    ("outcome", "requests", "code", "hint"),
    [
        (httpx.ConnectError("refused"), 2, "STT_UNREACHABLE", "請確認 Speaches 服務狀態"),
        (httpx.ReadTimeout("slow"), 2, "STT_TIMEOUT", "請確認 Speaches 服務狀態"),
        # 模型沒裝時服務回 404：不重試，告訴使用者怎麼裝
        (_error(404), 1, "STT_CONFIG", "POST http://stt.test/v1/models/whisper-x"),
        (_error(400), 1, "STT_REJECTED", None),
        (_error(500), 2, "STT_UPSTREAM", None),
    ],
    ids=["refused", "timeout", "model-missing", "bad-audio", "server-error"],
)
def test_whisper_failures(sleeps, outcome, requests, code, hint):
    server = Server(*[outcome] * requests)
    with pytest.raises(STTServiceError) as raised:
        _transcribe(_whisper(server))
    assert server.requests == requests and raised.value.error_code == code
    assert raised.value.message.startswith("STT 服務")
    if hint:
        assert hint in raised.value.message


@pytest.mark.parametrize("kwargs", [{"server_url": "", "model": "m"}, {"server_url": "http://x", "model": ""}])
def test_whisper_missing_settings_are_a_config_error(kwargs):
    with pytest.raises(STTServiceError) as raised:
        WhisperClient(**kwargs)
    assert raised.value.error_code == "STT_CONFIG"


@pytest.mark.parametrize("status", [401, 403])
def test_whisper_key_problems_do_not_say_to_install_the_model(sleeps, status):
    """401／403 是金鑰或權限：和模型有沒有裝無關，不能叫人去裝模型。"""
    server = Server(_error(status))
    with pytest.raises(STTServiceError) as raised:
        _transcribe(_whisper(server))
    assert server.requests == 1 and raised.value.error_code == "STT_CONFIG"
    assert "STT_SERVER_URL" in raised.value.message and "已安裝" not in raised.value.message


# ----------------------------------------------------------------------
# 回答不能當成評分結果（stt_llm 的評分器在後端判斷）
# ----------------------------------------------------------------------


def test_unusable_result_is_an_upstream_failure_worth_asking_again():
    """模型有回應、但內容不能當成分數：算上游的問題（再問一次有機會成功），訊息帶評分器的名字。"""
    error = unusable_result("STT+LLM 評分", "回傳的不是 JSON")

    assert isinstance(error, LLMServiceError) and error.kind is FailureKind.UPSTREAM
    assert error.message == "STT+LLM 評分 回傳的不是 JSON" and error.retryable is True
