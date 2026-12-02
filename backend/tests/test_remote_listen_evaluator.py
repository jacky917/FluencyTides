"""經由 LLM 服務、讓模型直接聽音檔的錄音評分器。

Tests for ``RemoteListenEvaluator``: the evaluation prompt it renders (with
or without Markdown, by endpoint type, as the three in-process evaluators
did), the multipart request it sends to the LLM service, and how the answer
and the service's errors come back.
"""

import asyncio
import logging
from unittest import mock

import httpx
import pytest

from app.core.dependencies import get_template_engine
from app.core.exceptions import FailureKind, LLMQuotaError, LLMServiceError, LLMServiceUnavailableError
from app.infrastructure.audio_evaluator import remote_evaluator
from app.infrastructure.audio_evaluator.base import BaseAudioEvaluator
from app.infrastructure.audio_evaluator.remote_evaluator import EVALUATION_SCHEMA, RemoteListenEvaluator
from app.infrastructure.call_record import speech_eval_calls
from app.infrastructure.llm import catalog, service_api
from tests.fake_llm_service import FakeLLMService, error_response

_TEMPLATE = "prompts/audio_evaluator.j2"
_TRILINGUAL = "prompts/anki/Speaking_Trilingual_JA.j2"


@pytest.fixture
def service():
    """假的 LLM 服務，端點目錄已經抓好。A fake service with the catalog already fetched."""
    with FakeLLMService().installed() as fake:
        asyncio.run(catalog.refresh())
        fake.requests.clear()
        fake.timeouts.clear()
        yield fake


def _evaluate(evaluator: RemoteListenEvaluator, filename: str = "rec_42_1700000000.ogg", **kwargs):
    arguments = {
        "prompt_text": "How was your weekend?",
        "context_text": "和同事閒聊",
        "reference_answers": ["It was great.", "Pretty good."],
        "target_language": "en-US",
        **kwargs,
    }
    return asyncio.run(evaluator.evaluate_audio(b"audio-bytes", filename, **arguments))


def _rendered(template: str, *, disable_markdown: bool, **overrides) -> str:
    values = {
        "prompt_text": "How was your weekend?",
        "context_text": "和同事閒聊",
        "reference_answers": ["It was great.", "Pretty good."],
        "reference_familiarity": [],
        "target_language": "en-US",
        **overrides,
    }
    return get_template_engine().render(template, disable_markdown=disable_markdown, **values)


# ----------------------------------------------------------------------
# 送出的請求（What is sent）
# ----------------------------------------------------------------------


def test_evaluation_sends_the_prompt_the_schema_and_the_audio(service):
    """一次評分＝一個 multipart 請求：request 部分是渲染好的提示詞與分數的 schema，audio 部分是音檔本體。"""
    evaluator = RemoteListenEvaluator(endpoint_id=" Audio ", model=" gemini-3.5-flash ", metadata={"route_key": "speaking"})

    result = _evaluate(evaluator)

    (sent,) = service.audio_requests()
    request = sent["request"]
    assert request.pop("request_id")
    assert request == {
        "endpoint": "audio",
        "model": "gemini-3.5-flash",
        "system_prompt": _rendered(_TEMPLATE, disable_markdown=True),
        "response_schema": EVALUATION_SCHEMA,
        "metadata": {"route_key": "speaking"},
    }
    assert sent["audio"] == {
        "content": b"audio-bytes", "filename": "rec_42_1700000000.ogg", "content_type": "audio/ogg",
    }
    assert (result.score, result.feedback, result.transcript) == (80, "不錯", "hello")
    assert result.evaluator_label == "gemini-3.5-flash"
    assert service.requests[0].headers["authorization"] == "Bearer backend-key"


@pytest.mark.parametrize(
    ("endpoint_id", "model", "disable_markdown"),
    [("audio", "gemini-3.5-flash", True), ("yinli", "m-audio", False)],
    ids=["gemini-native", "openai"],
)
@pytest.mark.parametrize("template", [_TEMPLATE, _TRILINGUAL])
def test_markdown_in_the_prompt_follows_the_endpoint_type(service, endpoint_id, model, disable_markdown, template):
    """``gemini-native`` 端點渲染樣板時關掉 Markdown，其他類型不關：和原本三個評分器各自的寫法相同。"""
    evaluator = RemoteListenEvaluator(endpoint_id=endpoint_id, model=model)

    _evaluate(evaluator, template_name=template, reference_familiarity=[3, None])

    expected = _rendered(template, disable_markdown=disable_markdown, reference_familiarity=[3, None])
    assert service.audio_requests()[0]["request"]["system_prompt"] == expected


def test_trilingual_template_really_differs_by_the_markdown_flag():
    """確認上面的測試有鑑別力：三語樣板開與關 Markdown 渲染出來的文字不一樣。"""
    assert _rendered(_TRILINGUAL, disable_markdown=True) != _rendered(_TRILINGUAL, disable_markdown=False)


def test_prompt_without_a_catalog_keeps_markdown(caplog):
    """端點清單不可用時不知道類型：照使用 Markdown 的版本渲染並留下紀錄，請求照樣送出。"""
    with FakeLLMService().installed() as service:
        evaluator = RemoteListenEvaluator(endpoint_id="audio", model="gemini-3.5-flash")
        with caplog.at_level(logging.WARNING, logger=remote_evaluator.__name__):
            result = _evaluate(evaluator, template_name=_TRILINGUAL)

        assert catalog.current() is None
        sent = service.audio_requests()[0]["request"]["system_prompt"]
        assert sent == _rendered(_TRILINGUAL, disable_markdown=False)
        assert result.score == 80 and "端點清單裡沒有 'audio'" in caplog.text


@pytest.mark.parametrize(
    ("filename", "content_type"),
    [
        ("rec.ogg", "audio/ogg"),
        ("REC.WAV", "audio/wav"),
        ("a.mp3", "audio/mpeg"),
        ("voice", "audio/ogg"),
        ("", "audio/ogg"),
    ],
)
def test_declared_audio_format_follows_the_file_name(service, filename, content_type):
    """副檔名決定宣稱的格式；認不得的一律當成 OGG（Telegram 的語音訊息）。"""
    _evaluate(RemoteListenEvaluator(endpoint_id="audio", model="gemini-3.5-flash"), filename)

    audio = service.audio_requests()[0]["audio"]
    assert audio["content_type"] == content_type
    assert audio["filename"] == (filename or "audio.ogg")


def test_evaluation_waits_long_enough_for_two_attempts_and_a_conversion(service):
    _evaluate(RemoteListenEvaluator(endpoint_id="audio", model="gemini-3.5-flash"))

    assert service.timeouts[0]["read"] == service_api.AUDIO_GENERATION_TIMEOUT == 300.0


# ----------------------------------------------------------------------
# 建構（Construction）
# ----------------------------------------------------------------------


def test_building_an_evaluator_sends_nothing(service):
    evaluator = RemoteListenEvaluator(endpoint_id="yinli", model="m-audio")

    assert service.requests == []
    assert isinstance(evaluator, BaseAudioEvaluator)
    assert (evaluator.endpoint_id, evaluator.model_name) == ("yinli", "m-audio")


@pytest.mark.parametrize(
    ("kwargs", "fragment"),
    [
        ({"endpoint_id": "audio", "model": " "}, "聽音檔的模型未設定"),
        ({"endpoint_id": "", "model": "gemini-3.5-flash"}, "端點 ID 為空"),
    ],
)
def test_missing_endpoint_or_model_is_a_config_error(kwargs, fragment):
    with pytest.raises(LLMServiceError) as raised:
        RemoteListenEvaluator(**kwargs)

    assert raised.value.error_code == "LLM_CONFIG" and fragment in raised.value.message


# ----------------------------------------------------------------------
# 回答與失敗（Answers and failures）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "parsed",
    [
        {"score": 180, "feedback": "x", "transcript": "y"},
        {"score": "high", "feedback": "x", "transcript": "y"},
        {"feedback": "x", "transcript": "y"},
        {"score": 80, "transcript": "y"},
        [80, "x", "y"],
        None,
    ],
    ids=["score-out-of-range", "score-not-a-number", "no-score", "no-feedback", "not-an-object", "nothing"],
)
def test_answer_that_is_not_a_score_is_an_upstream_failure(service, parsed):
    """回答不能當成分數：再評一次有機會合格，所以是 upstream（可以再試）。"""
    service.audio_parsed_data = parsed

    with pytest.raises(LLMServiceUnavailableError) as raised:
        _evaluate(RemoteListenEvaluator(endpoint_id="audio", model="gemini-3.5-flash"))

    assert raised.value.kind is FailureKind.UPSTREAM and raised.value.retryable is True
    assert "LLM 服務 回的評分結果格式錯誤" in raised.value.message


def test_score_without_a_transcript_is_accepted(service):
    """逐字稿是選填欄位：沒有也算合格的分數。"""
    service.audio_parsed_data = {"score": 55, "feedback": "還可以"}

    result = _evaluate(RemoteListenEvaluator(endpoint_id="audio", model="gemini-3.5-flash"))

    assert (result.score, result.transcript) == (55, "")


@pytest.mark.parametrize(
    ("response", "error_class", "code"),
    [
        (error_response(502, "LLM_QUOTA", "Gemini Native Audio 額度或速率限制（Quota）: 429", "quota", False), LLMQuotaError, "LLM_QUOTA"),
        (error_response(502, "LLM_UPSTREAM", "Gemini Native Audio 回傳空內容。", "upstream", True), LLMServiceUnavailableError, "LLM_UPSTREAM"),
        (error_response(502, "LLM_REJECTED", "音訊格式轉換失敗，無法發送給中轉站。", "rejected", False), LLMServiceError, "LLM_REJECTED"),
        (error_response(502, "LLM_CONFIG", "伺服器無法啟動 FFmpeg，沒辦法把音訊轉成中轉站收的格式。", "config", False), LLMServiceError, "LLM_CONFIG"),
        (error_response(413, "LLM_REJECTED", "LLM 服務：音檔太大（上限 20 MB）。", "rejected", False), LLMServiceError, "LLM_REJECTED"),
    ],
    ids=["quota", "empty-reply", "cannot-convert", "no-ffmpeg", "too-large"],
)
def test_service_errors_keep_their_class_code_and_message(service, response, error_class, code):
    message = response.json()["message"]
    service.queue("/v1/audio/structured", response)

    with pytest.raises(LLMServiceError) as raised:
        _evaluate(RemoteListenEvaluator(endpoint_id="audio", model="gemini-3.5-flash"))

    assert type(raised.value) is error_class
    assert (raised.value.error_code, raised.value.message) == (code, message)
    assert len(service.requests) == 1


def test_model_outside_the_audio_allowlist_is_reported_by_the_service(service):
    """白名單由服務把關：後端照送，服務回設定有誤。"""
    with pytest.raises(LLMServiceError) as raised:
        _evaluate(RemoteListenEvaluator(endpoint_id="claude-code", model="opus"))

    assert raised.value.error_code == "LLM_CONFIG" and "音訊白名單" in raised.value.message


def test_unreachable_service_is_retried_and_then_reported(service):
    """連不上服務：請求沒送到，重送安全（音檔會再傳一次）；三次都不行才回報。"""
    service.queue("/v1/audio/structured", httpx.ConnectError("refused"), httpx.ConnectError("refused"))
    with mock.patch("asyncio.sleep", new=mock.AsyncMock()):
        assert _evaluate(RemoteListenEvaluator(endpoint_id="audio", model="gemini-3.5-flash")).score == 80
    assert len(service.audio_requests()) == 3 and service.audio_requests()[2]["audio"]["content"] == b"audio-bytes"

    service.queue("/v1/audio/structured", *[httpx.ConnectError("refused")] * 3)
    with mock.patch("asyncio.sleep", new=mock.AsyncMock()), pytest.raises(LLMServiceError) as raised:
        _evaluate(RemoteListenEvaluator(endpoint_id="audio", model="gemini-3.5-flash"))
    assert raised.value.error_code == "LLM_UNREACHABLE" and raised.value.message.startswith("LLM 服務")


def test_timeout_is_not_retried(service):
    """送出之後等不到回答：服務可能還在評分，不重送。"""
    service.queue("/v1/audio/structured", httpx.ReadTimeout("slow"))

    with pytest.raises(LLMServiceError) as raised:
        _evaluate(RemoteListenEvaluator(endpoint_id="audio", model="gemini-3.5-flash"))

    assert raised.value.error_code == "LLM_TIMEOUT" and len(service.requests) == 1


def test_evaluations_are_recorded_for_the_dashboard(service):
    """儀表板的語音評分紀錄掛在基底類別上：走 LLM 服務的評分器照樣被記到。"""
    speech_eval_calls.clear()
    evaluator = RemoteListenEvaluator(endpoint_id="audio", model="gemini-3.5-flash")

    _evaluate(evaluator)
    assert speech_eval_calls.last_success is not None and speech_eval_calls.last_failure is None

    service.queue("/v1/audio/structured", error_response(502, "LLM_QUOTA", "額度用完 (Quota)", "quota", False))
    with pytest.raises(LLMQuotaError):
        _evaluate(evaluator)
    assert speech_eval_calls.last_failure is not None and "Quota" in speech_eval_calls.last_failure.error
    speech_eval_calls.clear()
