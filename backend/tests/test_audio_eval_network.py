"""錄音評分器與 Whisper 的網路層：重試、逾時、各拋什麼錯（outbound_requests_unify 計畫書 §4.9、§5）。

Tests for the transport-level behaviour of the recording evaluators and the Whisper client.
"""

import asyncio
import json
from unittest import mock

import httpx
import pytest
from google.genai import errors
from openai import AsyncOpenAI

from app.core.exceptions import (
    FailureKind,
    LLMQuotaError,
    LLMServiceError,
    LLMServiceUnavailableError,
    STTServiceError,
)
from app.infrastructure.audio_evaluator.gemini_client import GeminiNativeAudioEvaluator
from app.infrastructure.audio_evaluator.openai_client import OpenAIAudioEvaluator
from app.infrastructure.audio_evaluator.proxy_client import ProxyAudioEvaluator
from app.infrastructure.audio_evaluator.requests import EVALUATION_POLICY
from app.infrastructure.stt.whisper_client import WhisperClient

SCORE = {"score": 80, "feedback": "不錯", "transcript": "hello"}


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


def _completion(content: str | None) -> httpx.Response:
    return httpx.Response(200, json={
        "id": "c1", "object": "chat.completion", "created": 0, "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
    })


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


def _evaluate(evaluator):
    return asyncio.run(evaluator.evaluate_audio(b"audio", "a.mp3", "Say hello", "", ["hello"], "en-US"))


# ----------------------------------------------------------------------
# OpenAI 與中轉站評分器
# ----------------------------------------------------------------------


@pytest.fixture(params=[OpenAIAudioEvaluator, ProxyAudioEvaluator], ids=["openai", "proxy"])
def evaluator_class(request):
    return request.param


def _openai_evaluator(evaluator_class, server: Server):
    evaluator = evaluator_class(api_key="k", model="m", base_url="http://eval.test/v1")
    assert evaluator._client.max_retries == 0, "SDK 自己的重試要關掉"
    evaluator._client = _mock_openai(server)
    return evaluator


def test_policy_keeps_the_wait_within_two_minutes():
    """使用者在 Telegram 等分數：2 次嘗試、單次 90 秒、總共 120 秒。"""
    assert (EVALUATION_POLICY.attempts, EVALUATION_POLICY.attempt_timeout, EVALUATION_POLICY.deadline) == (2, 90.0, 120.0)


def test_evaluator_succeeds_after_one_transient_failure(evaluator_class, sleeps):
    server = Server(_error(503), _completion(json.dumps(SCORE)))
    result = _evaluate(_openai_evaluator(evaluator_class, server))
    assert result.score == 80 and server.requests == 2


def test_evaluator_gives_up_after_two_attempts(evaluator_class, sleeps):
    server = Server(_error(503), _error(503))
    with pytest.raises(LLMServiceUnavailableError) as raised:
        _evaluate(_openai_evaluator(evaluator_class, server))
    assert server.requests == 2 and raised.value.error_code == "LLM_UPSTREAM"


@pytest.mark.parametrize(
    ("response", "error_class", "code"),
    [
        (_error(401), LLMServiceError, "LLM_CONFIG"),
        (_error(404), LLMServiceError, "LLM_CONFIG"),
        (_error(400), LLMServiceError, "LLM_REJECTED"),
        (_error(429, code="insufficient_quota"), LLMQuotaError, "LLM_QUOTA"),
        (_error(429), LLMQuotaError, "LLM_RATE_LIMITED"),
    ],
    ids=["401", "404", "400", "quota", "rate-limited"],
)
def test_evaluator_errors_that_will_not_get_better(evaluator_class, sleeps, response, error_class, code):
    server = Server(response)
    with pytest.raises(error_class) as raised:
        _evaluate(_openai_evaluator(evaluator_class, server))
    assert server.requests == 1 and raised.value.error_code == code


@pytest.mark.parametrize(
    ("error", "code"),
    [(httpx.ConnectError("refused"), "LLM_UNREACHABLE"), (httpx.ReadTimeout("slow"), "LLM_TIMEOUT")],
    ids=["refused", "timeout"],
)
def test_evaluator_transport_errors(evaluator_class, sleeps, error, code):
    server = Server(error, error)
    with pytest.raises(LLMServiceError) as raised:
        _evaluate(_openai_evaluator(evaluator_class, server))
    assert server.requests == 2 and raised.value.error_code == code


@pytest.mark.parametrize("content", [None, "", "not json"], ids=["none", "empty", "not-json"])
def test_unusable_score_is_an_upstream_failure(evaluator_class, sleeps, content):
    """模型有回應但不能當分數用：再問一次有機會合格，所以是 upstream（可以再試）。"""
    server = Server(_completion(content))
    with pytest.raises(LLMServiceUnavailableError) as raised:
        _evaluate(_openai_evaluator(evaluator_class, server))
    assert raised.value.kind is FailureKind.UPSTREAM and raised.value.retryable is True


@pytest.mark.parametrize("evaluator", [OpenAIAudioEvaluator, ProxyAudioEvaluator, GeminiNativeAudioEvaluator])
@pytest.mark.parametrize("missing", ["api_key", "model"])
def test_missing_settings_are_a_config_error(evaluator, missing):
    kwargs = {"api_key": "k", "model": "m", missing: ""}
    with pytest.raises(LLMServiceError) as raised:
        evaluator(**kwargs)
    assert raised.value.error_code == "LLM_CONFIG"


# ----------------------------------------------------------------------
# Gemini 評分器
# ----------------------------------------------------------------------


def _gemini(*outcomes) -> tuple[GeminiNativeAudioEvaluator, mock.AsyncMock]:
    evaluator = GeminiNativeAudioEvaluator(api_key="k", model="m")
    fake = mock.AsyncMock(side_effect=list(outcomes))
    evaluator._client = mock.MagicMock()
    evaluator._client.aio.models.generate_content = fake
    return evaluator, fake


def _api_error(cls, code: int, status: str):
    return cls(code, {"error": {"code": code, "status": status, "message": "msg 503 429 UNAVAILABLE"}})


def test_gemini_evaluator_retries_a_server_error(sleeps):
    evaluator, fake = _gemini(
        _api_error(errors.ServerError, 503, "UNAVAILABLE"), mock.MagicMock(text=json.dumps(SCORE))
    )
    assert _evaluate(evaluator).score == 80 and fake.await_count == 2


def test_gemini_evaluator_quota_is_a_quota_error_and_not_retried(sleeps):
    """429 以前被當成一般失敗、還會重試；現在是額度錯誤，不重試。"""
    evaluator, fake = _gemini(_api_error(errors.ClientError, 429, "RESOURCE_EXHAUSTED"))
    with pytest.raises(LLMQuotaError) as raised:
        _evaluate(evaluator)
    assert fake.await_count == 1 and raised.value.error_code == "LLM_QUOTA"


def test_gemini_evaluator_decides_by_status_not_by_wording(sleeps):
    """400 的訊息裡碰巧有「503」「429」「UNAVAILABLE」也不重試：看的是狀態碼，不是字。"""
    evaluator, fake = _gemini(_api_error(errors.ClientError, 400, "INVALID_ARGUMENT"))
    with pytest.raises(LLMServiceError) as raised:
        _evaluate(evaluator)
    assert fake.await_count == 1 and raised.value.error_code == "LLM_REJECTED"


def test_gemini_evaluator_wraps_transport_errors(sleeps):
    """連線類的例外以前沒有攔、原樣漏出去；現在是帶類型的 LLMServiceError。"""
    evaluator, fake = _gemini(ConnectionResetError("reset"), ConnectionResetError("reset"))
    with pytest.raises(LLMServiceError) as raised:
        _evaluate(evaluator)
    assert fake.await_count == 2 and raised.value.error_code == "LLM_UPSTREAM"


def test_gemini_evaluator_wraps_unexpected_errors(sleeps):
    evaluator, _ = _gemini(KeyError("candidates"))
    with pytest.raises(LLMServiceError) as raised:
        _evaluate(evaluator)
    assert raised.value.kind is None and "KeyError" in raised.value.message


def test_gemini_evaluator_empty_reply(sleeps):
    evaluator, _ = _gemini(mock.MagicMock(text=""))
    with pytest.raises(LLMServiceUnavailableError):
        _evaluate(evaluator)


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
# 中轉站評分器的轉檔
# ----------------------------------------------------------------------


def _proxy_convert_failure(cause: BaseException | None):
    from app.infrastructure.ffmpeg.client import FfmpegClient, FfmpegError

    error = FfmpegError("ffmpeg failed")
    error.__cause__ = cause
    server = Server()
    evaluator = _openai_evaluator(ProxyAudioEvaluator, server)
    with mock.patch.object(FfmpegClient, "convert_to_mp3", mock.AsyncMock(side_effect=error)):
        with pytest.raises(LLMServiceError) as raised:
            asyncio.run(evaluator.evaluate_audio(b"audio", "a.ogg", "Say hello", "", ["hello"], "en-US"))
    assert server.requests == 0, "轉檔失敗就不送請求"
    return raised.value


def test_ffmpeg_that_cannot_start_is_a_server_setting():
    """FFmpeg 沒裝或路徑錯：是伺服器的設定問題，叫使用者重錄沒有用。"""
    error = _proxy_convert_failure(FileNotFoundError("ffmpeg"))
    assert (error.error_code, error.retryable) == ("LLM_CONFIG", False)
    assert "無法啟動 FFmpeg" in error.message


def test_ffmpeg_that_is_not_installed_is_a_server_setting():
    """完全沒裝時 FfmpegClient() 自己就拋 FileNotFoundError（不是 FfmpegError）：一樣要變成設定問題，不能原樣漏出去。"""
    from app.infrastructure.ffmpeg import client as ffmpeg_module

    server = Server()
    evaluator = _openai_evaluator(ProxyAudioEvaluator, server)
    with mock.patch.object(ffmpeg_module.shutil, "which", return_value=None):
        with pytest.raises(LLMServiceError) as raised:
            asyncio.run(evaluator.evaluate_audio(b"audio", "a.ogg", "Say hello", "", ["hello"], "en-US"))
    assert server.requests == 0
    assert (raised.value.error_code, raised.value.retryable) == ("LLM_CONFIG", False)
    assert "無法啟動 FFmpeg" in raised.value.message


def test_audio_that_cannot_be_converted_is_rejected():
    error = _proxy_convert_failure(None)
    assert (error.error_code, error.retryable) == ("LLM_REJECTED", False)
    assert "音訊格式轉換失敗" in error.message
