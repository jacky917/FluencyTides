"""三種送音檔的方式：送出什麼、怎麼重試、各拋什麼錯。

Tests for the three audio senders. What each one sends to its SDK is pinned
down exactly: the layouts came from the FluencyTides backend's recording
evaluators and the scores depend on them. The network behaviour (two
attempts, what is retried, which error each failure becomes) is carried
over from the backend's tests. No provider is called: the OpenAI SDK runs
against ``httpx.MockTransport`` and the google-genai call is replaced.
"""

import asyncio
import base64
import json
from unittest import mock

import httpx
import pytest
from google.genai import errors
from openai import AsyncOpenAI
from pydantic import SecretStr

from app.audio import senders
from app.audio.ffmpeg import FfmpegError
from app.audio.senders import (
    AUDIO_POLICY,
    AudioInput,
    GeminiAudioSender,
    OpenAIImageUrlAudioSender,
    OpenAIInputAudioSender,
    audio_kind,
    build_audio_sender,
    json_instruction,
    parse_reply,
)
from app.endpoints import Endpoint, ModelOption
from app.errors import FailureKind, LLMQuotaError, LLMServiceError, LLMServiceUnavailableError

SCORE = {"score": 80, "feedback": "不錯", "transcript": "hello"}

#: FluencyTides 的錄音評分用的 schema（後端送來的就是這一份）
EVALUATION_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "description": "總分 0-100"},
        "feedback": {"type": "string", "description": "AI 評語"},
        "transcript": {"type": "string", "description": "語音逐字稿"},
    },
    "required": ["score", "feedback", "transcript"],
    "additionalProperties": False,
}

OGG = AudioInput(data=b"ogg-bytes", kind="ogg", filename="rec_1.ogg")
WAV = AudioInput(data=b"wav-bytes", kind="wav", filename="a.wav")
MP3 = AudioInput(data=b"mp3-bytes", kind="mp3", filename="a.mp3")


def _openai_endpoint(transport: str = "input_audio", *, api_key: str | None = "k") -> Endpoint:
    return Endpoint(
        id="relay",
        type="openai",
        base_url="http://audio.test/v1",
        api_key=SecretStr(api_key) if api_key else None,
        audio_models=(ModelOption("m"),),
        audio_transport=transport,
        api_key_setting="LLM_ENDPOINTS__RELAY__API_KEY",
    )


def _gemini_endpoint(*, api_key: str | None = "k") -> Endpoint:
    return Endpoint(
        id="audio",
        type="gemini-native",
        api_key=SecretStr(api_key) if api_key else None,
        audio_models=(ModelOption("m"),),
        api_key_setting="LLM_ENDPOINTS__AUDIO__API_KEY",
    )


class Server:
    """假的端點：依序回 ``outcomes``（回應，或要拋的傳輸例外）；記下收到的每個請求 body。"""

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.bodies: list[dict] = []

    @property
    def requests(self) -> int:
        return len(self.bodies)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _completion(content: str | None) -> httpx.Response:
    return httpx.Response(200, json={
        "id": "c1", "object": "chat.completion", "created": 0, "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
    })


def _error(status: int, code: str | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": "nope", "code": code}})


@pytest.fixture(autouse=True)
def _ffmpeg_is_installed():
    """假裝有裝 FFmpeg：測試不依賴開發機或 CI 有沒有裝。Pretend FFmpeg is installed."""
    with mock.patch.object(senders, "find_ffmpeg", return_value="/usr/bin/ffmpeg"):
        yield


@pytest.fixture
def sleeps():
    with mock.patch("asyncio.sleep", new=mock.AsyncMock()) as fake:
        yield fake


@pytest.fixture(params=[OpenAIInputAudioSender, OpenAIImageUrlAudioSender], ids=["input-audio", "image-url"])
def sender_class(request):
    return request.param


def _openai_sender(sender_class, server: Server):
    transport = "image_url" if sender_class is OpenAIImageUrlAudioSender else "input_audio"
    sender = sender_class(endpoint=_openai_endpoint(transport), model="m")
    assert sender._client.max_retries == 0, "SDK 自己的重試要關掉"
    sender._client = AsyncOpenAI(
        api_key="k", base_url="http://audio.test/v1", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(server)),
    )
    return sender


def _gemini(*outcomes) -> tuple[GeminiAudioSender, mock.AsyncMock]:
    with mock.patch("google.genai.Client"):
        sender = GeminiAudioSender(endpoint=_gemini_endpoint(), model="m")
    fake = mock.AsyncMock(side_effect=list(outcomes))
    sender._client = mock.MagicMock()
    sender._client.aio.models.generate_content = fake
    return sender, fake


def _generate(sender, audio: AudioInput = MP3, **kwargs):
    arguments = {"system_prompt": "SYSTEM", "user_prompt": None, "response_schema": EVALUATION_SCHEMA, **kwargs}
    return asyncio.run(sender.generate(audio=audio, **arguments))


# ----------------------------------------------------------------------
# 送出的內容（What is sent）
# ----------------------------------------------------------------------


def test_input_audio_layout():
    """``input_audio``：提示詞當系統提示，音檔是 base64 的 input_audio，回應格式是 strict 的 json_schema。"""
    server = Server(_completion(json.dumps(SCORE)))

    result = _generate(_openai_sender(OpenAIInputAudioSender, server), OGG)

    assert server.bodies == [{
        "model": "m",
        "messages": [
            {"role": "system", "content": "SYSTEM"},
            {"role": "user", "content": [
                {"type": "text", "text": "請評估以下語音回覆："},
                {"type": "input_audio", "input_audio": {"data": base64.b64encode(b"ogg-bytes").decode(), "format": "ogg"}},
            ]},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "audio_evaluation", "schema": EVALUATION_SCHEMA, "strict": True},
        },
        "temperature": 0.3,
    }]
    assert result.parsed_data == SCORE and result.raw_content == json.dumps(SCORE)
    assert (result.model_name, result.attempt_count) == ("(relay)m", 1)


@pytest.mark.parametrize(("audio", "expected"), [(OGG, "ogg"), (WAV, "wav"), (MP3, "mp3")])
def test_input_audio_names_the_format(audio, expected):
    server = Server(_completion(json.dumps(SCORE)))

    _generate(_openai_sender(OpenAIInputAudioSender, server), audio)

    assert server.bodies[0]["messages"][1]["content"][1]["input_audio"]["format"] == expected


def test_image_url_layout():
    """偽裝成圖片：OGG 先轉 MP3，放進 image_url 的 data URI；``json_object`` 模式，系統提示後面接欄位說明。"""
    server = Server(_completion(json.dumps(SCORE)))
    sender = _openai_sender(OpenAIImageUrlAudioSender, server)

    with mock.patch.object(senders, "convert_to_mp3", mock.AsyncMock(return_value=b"converted-mp3")) as convert:
        _generate(sender, OGG)

    convert.assert_awaited_once_with(b"ogg-bytes")
    (body,) = server.bodies
    assert body["response_format"] == {"type": "json_object"} and body["temperature"] == 0.3
    system, user = body["messages"]
    assert system["content"] == (
        "SYSTEM\n\n請務必以 JSON 格式輸出，且必須包含以下欄位：\n{\n"
        '  "score": <integer，總分 0-100>,\n'
        '  "feedback": <string，AI 評語>,\n'
        '  "transcript": <string，語音逐字稿>\n'
        "}"
    )
    assert user["content"] == [
        {"type": "text", "text": "請評估附帶的語音回覆："},
        {"type": "image_url", "image_url": {"url": "data:audio/mp3;base64," + base64.b64encode(b"converted-mp3").decode()}},
    ]


@pytest.mark.parametrize(("audio", "mime"), [(WAV, "audio/wav"), (MP3, "audio/mp3")])
def test_image_url_sends_wav_and_mp3_as_they_are(audio, mime):
    """WAV 與 MP3 不用轉檔，原樣送出。"""
    server = Server(_completion(json.dumps(SCORE)))
    sender = _openai_sender(OpenAIImageUrlAudioSender, server)

    with mock.patch.object(senders, "convert_to_mp3", mock.AsyncMock()) as convert:
        _generate(sender, audio)

    convert.assert_not_awaited()
    url = server.bodies[0]["messages"][1]["content"][1]["image_url"]["url"]
    assert url == f"data:{mime};base64," + base64.b64encode(audio.data).decode()


def test_gemini_layout():
    """Gemini：提示詞是內容的第一段文字（不用 system instruction），音檔是 inline data，schema 走 response_json_schema。"""
    sender, fake = _gemini(mock.MagicMock(text=json.dumps(SCORE)))

    result = _generate(sender, OGG)

    kwargs = fake.await_args.kwargs
    assert kwargs["model"] == "m"
    prompt, part = kwargs["contents"]
    assert prompt == "SYSTEM"
    assert (part.inline_data.data, part.inline_data.mime_type) == (b"ogg-bytes", "audio/ogg")
    config = kwargs["config"]
    assert config.system_instruction is None and config.safety_settings is None
    assert (config.temperature, config.response_mime_type) == (0.3, "application/json")
    assert config.response_json_schema == EVALUATION_SCHEMA
    assert result.parsed_data == SCORE and result.model_name == "(audio)m"


@pytest.mark.parametrize(("audio", "mime"), [(WAV, "audio/wav"), (MP3, "audio/mpeg")])
def test_gemini_mime_type_follows_the_audio(audio, mime):
    sender, fake = _gemini(mock.MagicMock(text=json.dumps(SCORE)))

    _generate(sender, audio)

    assert fake.await_args.kwargs["contents"][1].inline_data.mime_type == mime


def test_user_prompt_and_temperature_are_passed_on():
    """呼叫端給了使用者訊息與 temperature：三種送法都照用（Gemini 把使用者訊息接在提示詞後面）。"""
    server = Server(_completion(json.dumps(SCORE)))
    _generate(_openai_sender(OpenAIInputAudioSender, server), user_prompt="聽這段", temperature=0.0)
    assert server.bodies[0]["messages"][1]["content"][0]["text"] == "聽這段"
    assert server.bodies[0]["temperature"] == 0.0

    sender, fake = _gemini(mock.MagicMock(text=json.dumps(SCORE)))
    _generate(sender, user_prompt="聽這段", temperature=1.0)
    assert fake.await_args.kwargs["contents"][0] == "SYSTEM\n\n聽這段"
    assert fake.await_args.kwargs["config"].temperature == 1.0


def test_schema_with_refs_is_flattened_before_sending():
    """schema 裡的 ``$defs``／``$ref`` 在送出前展平。"""
    nested = {
        "$defs": {"Inner": {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]}},
        "type": "object",
        "properties": {"inner": {"$ref": "#/$defs/Inner"}},
        "required": ["inner"],
    }
    server = Server(_completion('{"inner": {"value": "x"}}'))

    result = _generate(_openai_sender(OpenAIInputAudioSender, server), response_schema=nested)

    sent = server.bodies[0]["response_format"]["json_schema"]["schema"]
    assert "$defs" not in sent and sent["properties"]["inner"]["properties"] == {"value": {"type": "string"}}
    assert result.parsed_data == {"inner": {"value": "x"}}


# ----------------------------------------------------------------------
# 輔助函式（Helpers）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content_type", "filename", "expected"),
    [
        ("audio/ogg", "x.bin", "ogg"),
        ("audio/ogg; codecs=opus", None, "ogg"),
        ("AUDIO/WAV", "x", "wav"),
        ("audio/x-wav", "x", "wav"),
        ("audio/mpeg", "x", "mp3"),
        ("audio/mp3", "x", "mp3"),
        ("application/octet-stream", "rec_1.OGG", "ogg"),
        (None, "a.wav", "wav"),
        ("", "a.mp3", "mp3"),
        ("application/octet-stream", "a.flac", None),
        (None, None, None),
    ],
)
def test_audio_kind_looks_at_the_content_type_then_the_extension(content_type, filename, expected):
    assert audio_kind(content_type, filename) == expected


def test_json_instruction_for_a_nested_schema_includes_the_schema():
    """有巢狀結構的 schema 寫不成欄位清單：原樣附上 JSON Schema。"""
    nested = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "string"}}}}

    text = json_instruction(nested)

    assert text.startswith("\n\n請務必以 JSON 格式輸出，且必須符合以下 JSON Schema：\n")
    assert json.loads(text.split("：\n", 1)[1]) == nested


def test_json_instruction_without_descriptions_lists_the_types():
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}, "n": {"type": "number"}}}

    assert json_instruction(schema).endswith('{\n  "ok": <boolean>,\n  "n": <number>\n}')


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (json.dumps(SCORE), SCORE),
        ("```json\n" + json.dumps(SCORE) + "\n```", SCORE),
        ("```\n" + json.dumps(SCORE) + "```", SCORE),
        (json.dumps(SCORE) + "}", SCORE),
        ("  " + json.dumps(SCORE) + "\n\n後面多的說明", SCORE),
    ],
    ids=["plain", "json-fence", "bare-fence", "stray-brace", "trailing-text"],
)
def test_parse_reply_tolerates_fences_and_trailing_text(content, expected):
    assert parse_reply("X", content, EVALUATION_SCHEMA) == expected


@pytest.mark.parametrize(
    ("content", "fragment"),
    [
        (None, "X 回傳空內容。"),
        ("", "X 回傳空內容。"),
        ("not json", "X 的回答格式錯誤"),
        ("[1, 2]", "回答不是 JSON 物件"),
        ('{"score": 80, "feedback": "ok"}', "JSON 缺少必填欄位: transcript"),
    ],
)
def test_parse_reply_reports_an_unusable_answer(content, fragment):
    with pytest.raises(LLMServiceUnavailableError) as raised:
        parse_reply("X", content, EVALUATION_SCHEMA)

    assert raised.value.kind is FailureKind.UPSTREAM and fragment in raised.value.message


# ----------------------------------------------------------------------
# 建構（Construction）
# ----------------------------------------------------------------------


def test_sender_follows_the_endpoint():
    with mock.patch("google.genai.Client"):
        assert type(build_audio_sender(_gemini_endpoint(), "m")) is GeminiAudioSender
    assert type(build_audio_sender(_openai_endpoint("input_audio"), "m")) is OpenAIInputAudioSender
    assert type(build_audio_sender(_openai_endpoint("image_url"), "m")) is OpenAIImageUrlAudioSender


def test_endpoint_type_that_takes_no_audio_is_a_config_error():
    with pytest.raises(LLMServiceError) as raised:
        build_audio_sender(Endpoint(id="claude-code", type="claude-code"), "opus")

    assert raised.value.kind is FailureKind.CONFIG and "不能聽音檔" in raised.value.message


@pytest.mark.parametrize(
    ("endpoint", "model", "fragment"),
    [
        (_openai_endpoint(api_key=None), "m", "LLM_ENDPOINTS__RELAY__API_KEY 未設定"),
        (_openai_endpoint("image_url", api_key=None), "m", "LLM_ENDPOINTS__RELAY__API_KEY 未設定"),
        (_gemini_endpoint(api_key=None), "m", "LLM_ENDPOINTS__AUDIO__API_KEY 未設定"),
        (_openai_endpoint(), "  ", "聽音檔的模型未設定"),
    ],
)
def test_missing_settings_are_a_config_error(endpoint, model, fragment):
    with pytest.raises(LLMServiceError) as raised:
        build_audio_sender(endpoint, model)

    assert raised.value.error_code == "LLM_CONFIG" and fragment in raised.value.message


def test_image_url_sender_needs_ffmpeg():
    """偽裝成圖片的送法要用 FFmpeg 轉檔：沒裝的話建不出來（設定問題），不必等到有人錄音才發現。"""
    with mock.patch.object(senders, "find_ffmpeg", return_value=None):
        with pytest.raises(LLMServiceError) as raised:
            build_audio_sender(_openai_endpoint("image_url"), "m")
        build_audio_sender(_openai_endpoint("input_audio"), "m")

    assert raised.value.error_code == "LLM_CONFIG" and "無法啟動 FFmpeg" in raised.value.message


# ----------------------------------------------------------------------
# 網路層：OpenAI SDK 的兩種送法（Network behaviour of the two OpenAI senders）
# ----------------------------------------------------------------------


def test_policy_keeps_the_wait_within_two_minutes():
    """通常有人在等這個回答：2 次嘗試、單次 90 秒、總共 120 秒。"""
    assert (AUDIO_POLICY.attempts, AUDIO_POLICY.attempt_timeout, AUDIO_POLICY.deadline) == (2, 90.0, 120.0)


def test_sender_succeeds_after_one_transient_failure(sender_class, sleeps):
    server = Server(_error(503), _completion(json.dumps(SCORE)))

    result = _generate(_openai_sender(sender_class, server))

    assert result.parsed_data["score"] == 80 and server.requests == 2


def test_sender_gives_up_after_two_attempts(sender_class, sleeps):
    server = Server(_error(503), _error(503))

    with pytest.raises(LLMServiceUnavailableError) as raised:
        _generate(_openai_sender(sender_class, server))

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
def test_sender_errors_that_will_not_get_better(sender_class, sleeps, response, error_class, code):
    server = Server(response)

    with pytest.raises(error_class) as raised:
        _generate(_openai_sender(sender_class, server))

    assert server.requests == 1 and raised.value.error_code == code


@pytest.mark.parametrize(
    ("error", "code"),
    [(httpx.ConnectError("refused"), "LLM_UNREACHABLE"), (httpx.ReadTimeout("slow"), "LLM_TIMEOUT")],
    ids=["refused", "timeout"],
)
def test_sender_transport_errors(sender_class, sleeps, error, code):
    """連不上會再試一次；逾時不再試，因為同一個模型再等一輪多半也一樣。"""
    server = Server(error, error)

    with pytest.raises(LLMServiceError) as raised:
        _generate(_openai_sender(sender_class, server))

    expected_requests = 1 if code == "LLM_TIMEOUT" else 2
    assert server.requests == expected_requests and raised.value.error_code == code


@pytest.mark.parametrize("content", [None, "", "not json", '{"score": 1}'], ids=["none", "empty", "not-json", "missing"])
def test_unusable_answer_is_an_upstream_failure_and_not_asked_again(sender_class, sleeps, content):
    """模型有回答但不能用：再問一次有機會合格，所以是 upstream（可以再試），但這一層不自己再問。"""
    server = Server(_completion(content))

    with pytest.raises(LLMServiceUnavailableError) as raised:
        _generate(_openai_sender(sender_class, server))

    assert raised.value.kind is FailureKind.UPSTREAM and raised.value.retryable is True
    assert server.requests == 1


# ----------------------------------------------------------------------
# 網路層：Gemini（Network behaviour of the Gemini sender）
# ----------------------------------------------------------------------


def _api_error(cls, code: int, status: str):
    return cls(code, {"error": {"code": code, "status": status, "message": "msg 503 429 UNAVAILABLE"}})


def test_gemini_sender_retries_a_server_error(sleeps):
    sender, fake = _gemini(_api_error(errors.ServerError, 503, "UNAVAILABLE"), mock.MagicMock(text=json.dumps(SCORE)))

    assert _generate(sender).parsed_data["score"] == 80 and fake.await_count == 2


def test_gemini_sender_quota_is_a_quota_error_and_not_retried(sleeps):
    sender, fake = _gemini(_api_error(errors.ClientError, 429, "RESOURCE_EXHAUSTED"))

    with pytest.raises(LLMQuotaError) as raised:
        _generate(sender)

    assert fake.await_count == 1 and raised.value.error_code == "LLM_QUOTA"


def test_gemini_sender_decides_by_status_not_by_wording(sleeps):
    """400 的訊息裡碰巧有「503」「429」「UNAVAILABLE」也不重試：看的是狀態碼，不是字。"""
    sender, fake = _gemini(_api_error(errors.ClientError, 400, "INVALID_ARGUMENT"))

    with pytest.raises(LLMServiceError) as raised:
        _generate(sender)

    assert fake.await_count == 1 and raised.value.error_code == "LLM_REJECTED"


def test_gemini_sender_wraps_transport_errors(sleeps):
    sender, fake = _gemini(ConnectionResetError("reset"), ConnectionResetError("reset"))

    with pytest.raises(LLMServiceError) as raised:
        _generate(sender)

    assert fake.await_count == 2 and raised.value.error_code == "LLM_UPSTREAM"


def test_gemini_sender_wraps_unexpected_errors(sleeps):
    sender, _ = _gemini(KeyError("candidates"))

    with pytest.raises(LLMServiceError) as raised:
        _generate(sender)

    assert raised.value.kind is None and "KeyError" in raised.value.message


def test_gemini_sender_empty_reply(sleeps):
    sender, _ = _gemini(mock.MagicMock(text=""))

    with pytest.raises(LLMServiceUnavailableError):
        _generate(sender)


# ----------------------------------------------------------------------
# 轉檔失敗（Conversion failures）
# ----------------------------------------------------------------------


def _convert_failure(error: BaseException) -> LLMServiceError:
    server = Server()
    sender = _openai_sender(OpenAIImageUrlAudioSender, server)
    with mock.patch.object(senders, "convert_to_mp3", mock.AsyncMock(side_effect=error)):
        with pytest.raises(LLMServiceError) as raised:
            _generate(sender, OGG)
    assert server.requests == 0, "轉檔失敗就不送請求"
    return raised.value


def test_ffmpeg_that_runs_too_long_is_a_timeout_not_a_setting():
    """轉檔逾時：TimeoutError 也是 OSError，但這不是「FFmpeg 啟動不了」，不能叫人去改設定。"""
    failure = FfmpegError("FFmpeg 執行超過 60 秒，已中止")
    failure.__cause__ = TimeoutError()

    error = _convert_failure(failure)

    assert error.error_code == "LLM_TIMEOUT" and "無法啟動" not in error.message and "60" in error.message


def test_ffmpeg_that_cannot_start_is_a_server_setting():
    """FFmpeg 啟動不了：是伺服器的設定問題，叫使用者重錄沒有用。"""
    failure = FfmpegError("無法啟動 FFmpeg 子程序")
    failure.__cause__ = OSError("exec format error")

    error = _convert_failure(failure)

    assert (error.error_code, error.retryable) == ("LLM_CONFIG", False)
    assert "無法啟動 FFmpeg" in error.message


def test_ffmpeg_that_disappeared_is_a_server_setting():
    """建好送法之後 FFmpeg 不見了（拋 FileNotFoundError）：一樣是設定問題，不能原樣漏出去。"""
    error = _convert_failure(FileNotFoundError("ffmpeg"))

    assert (error.error_code, error.retryable) == ("LLM_CONFIG", False)


def test_audio_that_cannot_be_converted_is_rejected():
    """這段音檔轉不成中轉站收的格式：重送同一段也一樣。"""
    error = _convert_failure(FfmpegError("FFmpeg 執行失敗 (Exit 1): invalid data", 1))

    assert (error.error_code, error.retryable) == ("LLM_REJECTED", False)
    assert "音訊格式轉換失敗" in error.message
