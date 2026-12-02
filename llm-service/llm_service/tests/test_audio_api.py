"""帶音檔的生成的 API 測試，以及 FFmpeg 轉檔。

Tests for ``POST /v1/audio/structured`` (the multipart request, the checks
on the upload, the default audio model, failures) and for the in-memory
FFmpeg conversion. No model provider is called: the sender the service
would build is replaced by a fake that records what it was given.
"""

import asyncio
import io
import json
import wave
from unittest import mock

import pytest
from pydantic import SecretStr

from app import generation
from app.audio import ffmpeg
from app.audio.ffmpeg import FfmpegError, convert_to_mp3, find_ffmpeg
from app.config import LLMEndpointSettings
from app.errors import FailureKind, LLMQuotaError, LLMServiceError
from app.providers.result import LLMGenerateResult
from tests.conftest import LIMITED_KEY, bearer

_ERROR_FIELDS = {"error_code", "message", "kind", "retryable", "details"}
_SCHEMA = {
    "type": "object",
    "properties": {"score": {"type": "integer"}, "feedback": {"type": "string"}, "transcript": {"type": "string"}},
    "required": ["score", "feedback", "transcript"],
}
_SCORE = {"score": 80, "feedback": "不錯", "transcript": "hello"}


class FakeSender:
    """記下收到什麼、回固定結果（或拋指定錯誤）的假送法。A fake sender that records its calls."""

    def __init__(self, label: str, error: Exception | None) -> None:
        self.model_label = label
        self.error = error
        self.calls: list[dict] = []

    async def generate(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return LLMGenerateResult(
            raw_content=json.dumps(_SCORE), parsed_data=_SCORE, model_name=self.model_label, attempt_count=1
        )


@pytest.fixture(autouse=True)
def _endpoints(use_settings):
    """能聽音檔的 Gemini 端點 audio、能聽音檔的中轉站 relay，以及 claude-code 的白名單。"""
    use_settings(
        LLM_ENDPOINTS={
            "audio": LLMEndpointSettings(
                type="gemini-native",
                api_key=SecretStr("audio-key"),
                models=("gemini-3.5-flash",),
                audio_models=("gemini-3.5-flash", "gemini-3.1-flash-lite"),
            ),
            "relay": LLMEndpointSettings(
                base_url="https://relay.example/v1",
                api_key=SecretStr("relay-key"),
                models=("m1",),
                audio_models=("m-audio",),
                audio_transport="image_url",
            ),
        },
        LLM_CLAUDE_CODE_MODELS=("opus@low|high",),
    )


@pytest.fixture
def built(monkeypatch):
    """把建立送法的函式換成假的：記下端點與模型，回傳假送法。Replace the sender factory with a recording fake."""
    record: dict = {"args": [], "error": None, "senders": []}

    def build(endpoint, model):
        record["args"].append((endpoint.id, model))
        sender = FakeSender(f"({endpoint.id}){model}", record["error"])
        record["senders"].append(sender)
        return sender

    monkeypatch.setattr(generation, "build_audio_sender", build)
    return record


def _request(**fields) -> str:
    return json.dumps({"system_prompt": "請評分", "response_schema": _SCHEMA, **fields}, ensure_ascii=False)


def _post(client, request: str, *, audio=("rec_1.ogg", b"ogg-bytes", "audio/ogg"), key=None):
    files = {"audio": audio} if audio is not None else None
    return client.post("/v1/audio/structured", headers=bearer(key) if key else bearer(), data={"request": request}, files=files)


# ----------------------------------------------------------------------
# 成功的請求（A request that works）
# ----------------------------------------------------------------------


def test_audio_request_reaches_the_sender_and_answers_what_was_used(client, built):
    """multipart 的兩個部分都交到送法手上；回應帶實際用的端點、模型與標籤，effort 一律是 null。"""
    response = _post(
        client,
        _request(endpoint="Audio", model="gemini-3.5-flash", request_id="r-1", metadata={"route_key": "speaking"}),
    )

    assert response.status_code == 200
    body = response.json()
    assert body.pop("duration_ms") >= 0
    assert body == {
        "request_id": "r-1",
        "parsed_data": _SCORE,
        "raw_content": json.dumps(_SCORE),
        "model_label": "(audio)gemini-3.5-flash",
        "endpoint": "audio",
        "model": "gemini-3.5-flash",
        "effort": None,
        "resolved_from": "request",
        "attempt_count": 1,
    }
    assert response.headers["X-Request-ID"] == "r-1"
    assert built["args"] == [("audio", "gemini-3.5-flash")]
    (call,) = built["senders"][0].calls
    assert (call["system_prompt"], call["user_prompt"], call["response_schema"]) == ("請評分", None, _SCHEMA)
    assert call["temperature"] == 0.3
    assert (call["audio"].data, call["audio"].kind, call["audio"].filename) == (b"ogg-bytes", "ogg", "rec_1.ogg")


def test_user_prompt_and_temperature_are_optional_fields(client, built):
    response = _post(client, _request(endpoint="relay", model="m-audio", user_prompt="聽這段", temperature=0))

    assert response.status_code == 200
    call = built["senders"][0].calls[0]
    assert (call["user_prompt"], call["temperature"]) == ("聽這段", 0.0)


@pytest.mark.parametrize(
    ("audio", "kind"),
    [
        (("a.wav", b"x", "audio/wav"), "wav"),
        (("a.mp3", b"x", "audio/mpeg"), "mp3"),
        (("rec.ogg", b"x", "application/octet-stream"), "ogg"),
        (("voice", b"x", "audio/ogg; codecs=opus"), "ogg"),
    ],
)
def test_audio_kind_comes_from_the_content_type_or_the_file_name(client, built, audio, kind):
    assert _post(client, _request(endpoint="audio", model="gemini-3.5-flash"), audio=audio).status_code == 200
    assert built["senders"][0].calls[0]["audio"].kind == kind


# ----------------------------------------------------------------------
# 預設模型（The default audio model）
# ----------------------------------------------------------------------


def test_request_without_a_model_uses_the_audio_default(client, built):
    """沒指定模型：用預設模型的 audio 那一格（和文字那一格分開）。"""
    client.put("/v1/defaults/text", headers=bearer(), json={"endpoint": "claude-code", "model": "opus"})
    client.put("/v1/defaults/audio", headers=bearer(), json={"endpoint": "audio", "model": "gemini-3.1-flash-lite"})

    response = _post(client, _request())

    body = response.json()
    assert response.status_code == 200
    assert (body["endpoint"], body["model"], body["resolved_from"]) == ("audio", "gemini-3.1-flash-lite", "app_default")


def test_no_model_and_no_audio_default_is_a_config_error(client, built):
    """沒指定模型、也沒有音訊的預設：LLM_CONFIG（文字的預設不會被拿來頂替）。"""
    client.put("/v1/defaults/text", headers=bearer(), json={"endpoint": "claude-code", "model": "opus"})

    response = _post(client, _request())

    assert response.status_code == 502 and response.json()["error_code"] == "LLM_CONFIG"
    assert "沒有設定音訊的預設模型" in response.json()["message"]
    assert built["args"] == []


# ----------------------------------------------------------------------
# 被擋下的請求（Requests that are turned down）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("request_part", "fragment"),
    [
        ("not json", "request 部分"),
        (json.dumps({"response_schema": _SCHEMA}), "system_prompt"),
        (json.dumps({"system_prompt": "s"}), "response_schema"),
        (_request(endpoint="audio"), "endpoint 與 model 要一起給"),
        (_request(endpoint="audio", model="gemini-3.5-flash", effort="high"), "effort"),
        (_request(endpoint="audio", model="gemini-3.5-flash", temperature=3), "temperature"),
    ],
)
def test_malformed_request_part_is_rejected(client, built, request_part, fragment):
    response = _post(client, request_part)

    assert response.status_code == 422
    assert response.json()["error_code"] == "LLM_REJECTED" and fragment in response.json()["message"]
    assert set(response.json()) == _ERROR_FIELDS and built["args"] == []


def test_missing_parts_are_rejected(client, built):
    """少了 request 或 audio 部分：422。"""
    no_audio = _post(client, _request(endpoint="audio", model="gemini-3.5-flash"), audio=None)
    no_request = client.post(
        "/v1/audio/structured", headers=bearer(), files={"audio": ("a.ogg", b"x", "audio/ogg")}
    )

    for response in (no_audio, no_request):
        assert response.status_code == 422 and response.json()["error_code"] == "LLM_REJECTED"


def test_empty_audio_is_rejected(client, built):
    response = _post(client, _request(endpoint="audio", model="gemini-3.5-flash"), audio=("a.ogg", b"", "audio/ogg"))

    assert response.status_code == 422 and "音檔是空的" in response.json()["message"]


def test_audio_of_an_unknown_kind_is_rejected(client, built):
    response = _post(
        client, _request(endpoint="audio", model="gemini-3.5-flash"), audio=("a.flac", b"x", "audio/flac")
    )

    assert response.status_code == 422 and "看不出音檔的格式" in response.json()["message"]
    assert built["args"] == []


def test_oversized_audio_is_rejected_with_413(client, built, use_settings):
    """音檔超過上限：413、LLM_REJECTED，不交給送法。剛好等於上限的可以。"""
    use_settings(LLMSVC_MAX_AUDIO_BYTES=10)
    request = _request(endpoint="audio", model="gemini-3.5-flash")

    too_large = _post(client, request, audio=("a.ogg", b"x" * 11, "audio/ogg"))
    at_limit = _post(client, request, audio=("a.ogg", b"x" * 10, "audio/ogg"))

    assert too_large.status_code == 413 and too_large.json()["error_code"] == "LLM_REJECTED"
    assert "LLMSVC_MAX_AUDIO_BYTES" in too_large.json()["message"]
    assert at_limit.status_code == 200 and len(built["senders"]) == 1


@pytest.mark.parametrize(
    ("fields", "status", "fragment"),
    [
        ({"endpoint": "audio", "model": "not-audio"}, 502, "音訊白名單"),
        ({"endpoint": "relay", "model": "m1"}, 502, "音訊白名單"),
        ({"endpoint": "claude-code", "model": "opus"}, 502, "音訊白名單"),
        ({"endpoint": "missing", "model": "m"}, 502, "不存在"),
    ],
)
def test_model_must_be_in_the_audio_allowlist(client, built, fields, status, fragment):
    """模型要在音訊白名單內；只在文字白名單裡的模型不能拿來聽音檔。"""
    response = _post(client, _request(**fields))

    assert response.status_code == status and fragment in response.json()["message"]
    assert response.json()["error_code"] == "LLM_CONFIG" and built["args"] == []


def test_endpoint_the_key_may_not_use_is_forbidden(client, built):
    response = _post(client, _request(endpoint="audio", model="gemini-3.5-flash"), key=LIMITED_KEY)

    assert response.status_code == 403 and built["args"] == []


def test_route_needs_a_key(client):
    response = client.post(
        "/v1/audio/structured", data={"request": _request()}, files={"audio": ("a.ogg", b"x", "audio/ogg")}
    )

    assert response.status_code == 401


# ----------------------------------------------------------------------
# 失敗（Failures）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (LLMQuotaError("Gemini Native Audio 額度或速率限制（Quota）: 429"), "LLM_QUOTA"),
        (LLMServiceError.of(FailureKind.UPSTREAM, "Gemini Native Audio 回傳空內容。"), "LLM_UPSTREAM"),
        (LLMServiceError.of(FailureKind.REJECTED, "音訊格式轉換失敗，無法發送給中轉站。"), "LLM_REJECTED"),
        (LLMServiceError.of(FailureKind.CONFIG, "伺服器無法啟動 FFmpeg，沒辦法把音訊轉成中轉站收的格式。"), "LLM_CONFIG"),
    ],
)
def test_failure_reaches_the_caller_unchanged_and_is_recorded(client, built, error, code):
    built["error"] = error

    response = _post(client, _request(endpoint="audio", model="gemini-3.5-flash", request_id="r-9"))

    assert response.status_code == 502
    assert (response.json()["error_code"], response.json()["message"]) == (code, error.message)
    assert response.headers["X-Request-ID"] == "r-9"
    status = client.get("/v1/status", headers=bearer()).json()
    audio = next(endpoint for endpoint in status["endpoints"] if endpoint["id"] == "audio")
    assert audio["last_failure_code"] == code


def test_check_builds_the_audio_sender_without_sending(client, built):
    """``POST /v1/check`` 加 ``audio: true``：建一次送法（靜態檢查），不送任何請求。"""
    response = client.post(
        "/v1/check", headers=bearer(), json={"endpoint": "relay", "model": "m-audio", "audio": True}
    )

    assert response.status_code == 200 and response.json()["model_label"] == "(relay)m-audio"
    assert built["args"] == [("relay", "m-audio")] and built["senders"][0].calls == []


def test_check_reports_an_audio_sender_that_cannot_be_built(client, monkeypatch):
    def fail(_endpoint, _model):
        raise LLMServiceError.of(FailureKind.CONFIG, "伺服器無法啟動 FFmpeg，沒辦法把音訊轉成中轉站收的格式。")

    monkeypatch.setattr(generation, "build_audio_sender", fail)

    response = client.post(
        "/v1/check", headers=bearer(), json={"endpoint": "relay", "model": "m-audio", "audio": True}
    )

    assert response.status_code == 502 and "FFmpeg" in response.json()["message"]


def test_endpoint_whose_audio_sender_cannot_be_built_is_not_ready(client):
    """偽裝成圖片的送法需要 FFmpeg：沒裝時端點清單裡 ``ready`` 為 false。"""
    from app.audio import senders

    with mock.patch.object(senders, "find_ffmpeg", return_value=None), mock.patch("google.genai.Client"):
        endpoints = client.get("/v1/endpoints", headers=bearer()).json()["endpoints"]

    relay = next(endpoint for endpoint in endpoints if endpoint["id"] == "relay")
    audio = next(endpoint for endpoint in endpoints if endpoint["id"] == "audio")
    assert relay["ready"] is False and "FFmpeg" in relay["problem"]
    assert audio["ready"] is True


# ----------------------------------------------------------------------
# FFmpeg 轉檔（The FFmpeg conversion）
# ----------------------------------------------------------------------


def _tiny_wav() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(8000)
        output.writeframes(b"\x00\x00" * 800)
    return buffer.getvalue()


@pytest.mark.skipif(find_ffmpeg() is None, reason="這台機器沒有裝 FFmpeg")
def test_real_ffmpeg_converts_audio_to_mp3():
    """真的用 FFmpeg 把一小段 WAV 轉成 MP3（有裝 FFmpeg 的機器才跑）。"""
    converted = asyncio.run(convert_to_mp3(_tiny_wav()))

    assert len(converted) > 100
    assert converted[:3] == b"ID3" or converted[0] == 0xFF


@pytest.mark.skipif(find_ffmpeg() is None, reason="這台機器沒有裝 FFmpeg")
def test_real_ffmpeg_reports_audio_it_cannot_read():
    with pytest.raises(FfmpegError) as raised:
        asyncio.run(convert_to_mp3(b"this is not audio"))

    assert raised.value.return_code not in (None, 0) and raised.value.__cause__ is None


def test_conversion_without_ffmpeg_raises_file_not_found():
    with mock.patch.object(ffmpeg, "find_ffmpeg", return_value=None):
        with pytest.raises(FileNotFoundError):
            asyncio.run(convert_to_mp3(b"x"))


def test_ffmpeg_that_cannot_start_keeps_the_os_error_as_the_cause():
    """啟動不了（例如檔案不是可執行檔）：FfmpegError 的原因是那個 OSError，呼叫端據此判斷是設定問題。"""
    with mock.patch.object(ffmpeg, "find_ffmpeg", return_value="/x/ffmpeg"), \
         mock.patch("asyncio.create_subprocess_exec", side_effect=PermissionError("denied")):
        with pytest.raises(FfmpegError) as raised:
            asyncio.run(convert_to_mp3(b"x"))

    assert isinstance(raised.value.__cause__, OSError)
