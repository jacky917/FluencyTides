"""TTS 引擎層：VoicePeak 引擎的錯誤分類、registry 的設定與自動發現、重試政策。

The TTS engine layer: how the VoicePeak engine classifies failures, how the registry reads settings and finds
engines, and the retry policy. No request reaches a real service: VoicePeakService is faked with httpx.MockTransport.
"""

import asyncio
import json
import logging
import struct

import httpx
import pytest

from app.core.config import Settings
from app.infrastructure.tts.base import EngineSettings, RetryPolicy, TTSAudio, TTSEngine, TTSVoice
from app.infrastructure.tts.engines.voicepeak import VoicePeakEngine, VoicePeakSettings
from app.infrastructure.tts.errors import TTSEngineError, TTSFailureKind
from app.infrastructure.tts.registry import TTSRegistry, discover_engine_types
from app.infrastructure.tts.retry import run_with_retry

CATALOG = {
    "voicepeak_version": "1.2.23",
    "voices": [
        {"id": "frimomen", "name": "フリモメン", "name_en": "Frimomen", "emotions": []},
        {"id": "maki", "name": "弦巻マキ", "name_en": "Tsurumaki Maki", "emotions": []},
        {"id": "kou", "name": "水奈瀬コウ", "name_en": "Minase Kou", "emotions": []},
    ],
}


def wav_bytes(samples: int = 10) -> bytes:
    """A tiny valid PCM wav (mono, 16-bit, 48 kHz)."""
    data = b"\x00\x00" * samples
    fmt = struct.pack("<HHIIHH", 1, 1, 48000, 96000, 2, 16)
    body = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(data)) + data
    return b"RIFF" + struct.pack("<I", len(body)) + body


class FakeService:
    """A fake VoicePeakService: answers by path, records each request."""

    def __init__(self, speech=None, voices=None):
        self.speech = speech or (lambda request: httpx.Response(200, content=wav_bytes(), headers={"content-type": "audio/wav"}))
        self.voices = voices or (lambda request: httpx.Response(200, json=CATALOG))
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/v1/audio/speech":
            return self.speech(request)
        if request.url.path == "/v1/voicepeak/voices":
            return self.voices(request)
        return httpx.Response(404, json={"detail": "Not Found"})


def engine_for(service: FakeService, **fields) -> VoicePeakEngine:
    settings = VoicePeakSettings.model_validate({"BASE_URL": "http://vp.test:8000", **fields})
    return VoicePeakEngine("voicepeak", settings, transport=httpx.MockTransport(service))


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- VoicePeak 引擎


def test_synthesize_sends_the_contract_fields_and_returns_the_wav():
    service = FakeService()
    engine = engine_for(service, SPEED="1.2")
    audio = run(engine.synthesize("こんにちは", "maki", "JA"))
    assert audio == TTSAudio(data=wav_bytes(), format="wav")
    (request,) = service.requests
    assert request.method == "POST"
    assert str(request.url) == "http://vp.test:8000/v1/audio/speech"
    assert json.loads(request.content) == {"input": "こんにちは", "voice": "maki", "speed": 1.2, "response_format": "wav"}


def test_voices_read_japanese_and_are_cached():
    service = FakeService()
    engine = engine_for(service)
    voices = run(engine.list_voices())
    assert [voice.full_id for voice in voices] == ["voicepeak:frimomen", "voicepeak:maki", "voicepeak:kou"]
    assert voices[1].name == "弦巻マキ"
    assert all(voice.languages == frozenset({"JA"}) for voice in voices)
    run(engine.list_voices())
    assert len(service.requests) == 1


def test_a_failed_voice_list_is_not_cached():
    calls = []

    def voices(request):
        calls.append(request)
        return httpx.Response(500) if len(calls) == 1 else httpx.Response(200, json=CATALOG)

    engine = engine_for(FakeService(voices=voices))
    with pytest.raises(TTSEngineError) as caught:
        run(engine.list_voices())
    assert caught.value.kind is TTSFailureKind.UPSTREAM
    assert len(run(engine.list_voices())) == 3


def test_languages_setting_overrides_the_default():
    engine = engine_for(FakeService(), LANGUAGES="ja, en")
    assert engine.languages == frozenset({"JA", "EN"})
    assert run(engine.list_voices())[0].languages == frozenset({"JA", "EN"})


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, TTSFailureKind.REJECTED),
        (422, TTSFailureKind.REJECTED),
        (401, TTSFailureKind.CONFIG),
        (404, TTSFailureKind.CONFIG),
        (429, TTSFailureKind.RATE_LIMITED),
        (500, TTSFailureKind.UPSTREAM),
        (503, TTSFailureKind.UPSTREAM),
    ],
)
def test_status_codes_are_classified(status, kind):
    engine = engine_for(FakeService(speech=lambda request: httpx.Response(status, json={"detail": "x"})))
    with pytest.raises(TTSEngineError) as caught:
        run(engine.synthesize("テスト", "maki", "JA"))
    assert caught.value.kind is kind
    assert caught.value.error_code == f"TTS_{kind.name}"
    assert caught.value.engine_id == "voicepeak"


def test_rejected_text_shows_the_service_reason():
    detail = "沒有可發音的文字（只有空白、標點或符號）"
    engine = engine_for(FakeService(speech=lambda request: httpx.Response(400, json={"detail": detail})))
    with pytest.raises(TTSEngineError) as caught:
        run(engine.synthesize("。。", "maki", "JA"))
    assert caught.value.message == f"這段文字念不了：{detail}"
    assert caught.value.http_status == 422


def test_validation_errors_are_joined():
    body = {"detail": [{"loc": ["body", "voice"], "msg": "Input should be 'frimomen', 'maki' or 'kou'"}]}
    engine = engine_for(FakeService(speech=lambda request: httpx.Response(422, json=body)))
    with pytest.raises(TTSEngineError) as caught:
        run(engine.synthesize("テスト", "nobody", "JA"))
    assert "Input should be 'frimomen', 'maki' or 'kou'" in caught.value.message


def test_a_reply_that_is_not_a_wav_is_the_service_fault():
    engine = engine_for(FakeService(speech=lambda request: httpx.Response(200, content=b"<html>proxy</html>")))
    with pytest.raises(TTSEngineError) as caught:
        run(engine.synthesize("テスト", "maki", "JA"))
    assert caught.value.kind is TTSFailureKind.UPSTREAM


@pytest.mark.parametrize(
    ("exception", "kind"),
    [
        (httpx.ConnectError("refused"), TTSFailureKind.UNREACHABLE),
        (httpx.ConnectTimeout("slow connect"), TTSFailureKind.UNREACHABLE),
        (httpx.ReadTimeout("queued"), TTSFailureKind.TIMEOUT),
        (httpx.RemoteProtocolError("dropped"), TTSFailureKind.UPSTREAM),
        (httpx.ReadError("reset"), TTSFailureKind.UPSTREAM),
    ],
)
def test_transport_failures_are_classified(exception, kind):
    def speech(request):
        raise exception

    engine = engine_for(FakeService(speech=speech))
    with pytest.raises(TTSEngineError) as caught:
        run(engine.synthesize("テスト", "maki", "JA"))
    assert caught.value.kind is kind


def test_only_unreachable_is_retried():
    """服務已在內部重試、而且會排隊：逾時與 5xx 不重送，只有根本沒送到的才重送。"""
    policy = engine_for(FakeService()).retry_policy()
    assert policy.retry_on == frozenset({TTSFailureKind.UNREACHABLE})


@pytest.mark.parametrize(
    "fields",
    [{}, {"BASE_URL": "vp.test:8000"}, {"BASE_URL": "http://x", "SPEED": "3"}, {"BASE_URL": "http://x", "TIMEOUT": "0"}],
)
def test_bad_settings_are_refused(fields):
    with pytest.raises(ValueError):
        VoicePeakSettings.model_validate(fields)


def test_unknown_setting_fields_are_refused():
    """打錯字（例如 BASEURL）要被回報，不能默默忽略。"""
    with pytest.raises(ValueError):
        VoicePeakSettings.model_validate({"BASE_URL": "http://x", "BASEURL": "http://y"})


def test_unknown_language_codes_are_refused():
    with pytest.raises(ValueError):
        EngineSettings.model_validate({"LANGUAGES": "JA,KR"})


# ---------------------------------------------------------------- 重試


def failing_then(results):
    """An operation that raises or returns each item of ``results`` in turn."""
    calls = []

    async def operation():
        item = results[len(calls)]
        calls.append(item)
        if isinstance(item, BaseException):
            raise item
        return item

    return operation, calls


def unreachable():
    return TTSEngineError(TTSFailureKind.UNREACHABLE, "off", engine_id="voicepeak")


def test_retry_until_success_and_report_each_retry(monkeypatch):
    sleeps = []

    async def no_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr("app.infrastructure.tts.retry.asyncio.sleep", no_sleep)
    progress = []

    async def on_retry(attempt, total):
        progress.append((attempt, total))

    operation, calls = failing_then([unreachable(), unreachable(), "ok"])
    policy = RetryPolicy(retry_on=frozenset({TTSFailureKind.UNREACHABLE}), max_retries=2, base_delay=1.0)
    assert run(run_with_retry(operation, policy, deadline=10, on_retry=on_retry)) == "ok"
    assert len(calls) == 3
    assert progress == [(2, 3), (3, 3)]
    assert sleeps == [1.0, 2.0]


def test_the_last_failure_is_raised_when_retries_run_out(monkeypatch):
    async def no_sleep(seconds):
        return None

    monkeypatch.setattr("app.infrastructure.tts.retry.asyncio.sleep", no_sleep)
    last = unreachable()
    operation, calls = failing_then([unreachable(), last])
    policy = RetryPolicy(retry_on=frozenset({TTSFailureKind.UNREACHABLE}), max_retries=1)
    with pytest.raises(TTSEngineError) as caught:
        run(run_with_retry(operation, policy, deadline=10))
    assert caught.value is last
    assert len(calls) == 2


def test_kinds_outside_the_policy_are_not_retried():
    rejected = TTSEngineError(TTSFailureKind.REJECTED, "bad text")
    operation, calls = failing_then([rejected, "never"])
    policy = RetryPolicy(retry_on=frozenset({TTSFailureKind.UNREACHABLE}))
    with pytest.raises(TTSEngineError) as caught:
        run(run_with_retry(operation, policy, deadline=10))
    assert caught.value is rejected
    assert len(calls) == 1


def test_the_deadline_covers_every_attempt():
    async def slow():
        await asyncio.sleep(5)

    policy = RetryPolicy(retry_on=frozenset({TTSFailureKind.UNREACHABLE}))
    with pytest.raises(TTSEngineError) as caught:
        run(run_with_retry(slow, policy, deadline=0.05, engine_id="voicepeak"))
    assert caught.value.kind is TTSFailureKind.TIMEOUT
    assert caught.value.engine_id == "voicepeak"


def test_a_failing_progress_callback_does_not_stop_the_retry(monkeypatch, caplog):
    async def no_sleep(seconds):
        return None

    monkeypatch.setattr("app.infrastructure.tts.retry.asyncio.sleep", no_sleep)

    async def broken(attempt, total):
        raise RuntimeError("message deleted")

    operation, _ = failing_then([unreachable(), "ok"])
    policy = RetryPolicy(retry_on=frozenset({TTSFailureKind.UNREACHABLE}))
    with caplog.at_level(logging.WARNING):
        assert run(run_with_retry(operation, policy, deadline=10, on_retry=broken)) == "ok"
    assert "進度回調失敗" in caplog.text


# ---------------------------------------------------------------- registry


class FakeEngine(TTSEngine):
    """An engine with fixed voices, for registry tests."""

    DEFAULT_LANGUAGES = frozenset({"EN"})
    VOICES = ("alloy", "coral")

    def retry_policy(self):
        return RetryPolicy(retry_on=frozenset())

    @property
    def deadline(self):
        return 10.0

    async def list_voices(self):
        return [TTSVoice(self.engine_id, voice, voice.title(), self.languages) for voice in self.VOICES]

    async def synthesize(self, text, voice_id, language):
        return TTSAudio(data=b"", format="mp3")


class DownEngine(FakeEngine):
    async def list_voices(self):
        raise TTSEngineError(TTSFailureKind.UNREACHABLE, "off", engine_id=self.engine_id)


def registry(engines, defaults=None, **kwargs):
    types = {"fake": FakeEngine, "down": DownEngine, "voicepeak": VoicePeakEngine}
    return TTSRegistry(engines, defaults or {}, engine_types=types, **kwargs)


def test_discovery_finds_voicepeak_by_its_module_name():
    types, broken = discover_engine_types()
    assert types["voicepeak"] is VoicePeakEngine
    assert broken == {}


def test_the_type_defaults_to_the_id_and_ids_are_case_insensitive():
    reg = registry({"VoicePeak": {"base_url": "http://vp.test"}})
    assert isinstance(reg.engine("VOICEPEAK"), VoicePeakEngine)
    assert [(s.engine_id, s.engine_type, s.available) for s in reg.statuses] == [("voicepeak", "voicepeak", True)]


def test_type_lets_two_groups_share_one_engine_module():
    reg = registry({"voicepeak": {"BASE_URL": "http://a"}, "spare": {"TYPE": "voicepeak", "BASE_URL": "http://b"}})
    assert reg.engine("spare").settings.BASE_URL == "http://b"
    assert reg.engine("voicepeak").settings.BASE_URL == "http://a"


def test_a_bad_group_is_disabled_and_the_others_keep_working(caplog):
    with caplog.at_level(logging.ERROR):
        reg = registry({"voicepeak": {"BASE_URL": "nope"}, "fake": {}})
    assert reg.engine("voicepeak") is None
    assert reg.engine("fake") is not None
    status = next(s for s in reg.statuses if s.engine_id == "voicepeak")
    assert not status.available
    assert "BASE_URL" in status.reason
    assert "voicepeak" in caplog.text


@pytest.mark.parametrize(
    ("engines", "reason"),
    [
        ({"nothing": {}}, "沒有 nothing 這種引擎"),
        ({"fake": "x"}, "TTS_ENGINES__FAKE__"),
        ({"9bad": {}}, "ID 只能"),
        ({"fake": {"ENABLED": "false"}}, "已停用"),
    ],
)
def test_reasons_an_engine_is_not_enabled(engines, reason):
    (status,) = registry(engines).statuses
    assert not status.available
    assert reason in status.reason


def test_a_module_that_fails_to_import_is_reported():
    reg = TTSRegistry({"broken": {}}, {}, engine_types={}, broken_types={"broken": "模組載入失敗：SyntaxError"})
    (status,) = reg.statuses
    assert status.reason == "模組載入失敗：SyntaxError"


def test_setting_the_top_level_directly_is_ignored_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING):
        reg = registry("voicepeak")
    assert reg.statuses == []
    assert "TTS_ENGINES 不應直接設值" in caplog.text


def test_voices_are_filtered_by_language_and_the_default_comes_first():
    reg = registry({"fake": {"LANGUAGES": "EN,ZH"}}, {"en": "fake:coral"})
    assert [voice.full_id for voice in run(reg.voices("EN"))] == ["fake:coral", "fake:alloy"]
    assert run(reg.voices("JA")) == []
    assert reg.languages() == frozenset({"EN", "ZH"})


def test_an_unknown_default_voice_falls_back_to_the_first(caplog):
    reg = registry({"fake": {}}, {"EN": "fake:nobody"})
    with caplog.at_level(logging.WARNING):
        assert reg.default_voice_id("EN", run(reg.voices("EN"))) == "fake:alloy"
    assert "TTS_DEFAULT_VOICES__EN" in caplog.text


def test_an_engine_that_is_down_does_not_hide_the_others():
    reg = registry({"fake": {}, "down": {}})
    assert [voice.full_id for voice in run(reg.voices("EN"))] == ["fake:alloy", "fake:coral"]


def test_when_every_engine_is_down_the_failure_is_raised():
    """服務沒開不能被誤當成「沒有角色能念這個語言」。"""
    reg = registry({"down": {}})
    with pytest.raises(TTSEngineError) as caught:
        run(reg.voices("EN"))
    assert caught.value.kind is TTSFailureKind.UNREACHABLE


def test_find_voice_by_full_id():
    reg = registry({"fake": {}})
    assert run(reg.find_voice("fake:coral")).name == "Coral"
    assert run(reg.find_voice("fake:nobody")) is None
    assert run(reg.find_voice("other:coral")) is None
    assert run(reg.find_voice("fake")) is None


def test_the_settings_are_nested_from_the_environment(monkeypatch):
    monkeypatch.setenv("TTS_ENGINES__VOICEPEAK__BASE_URL", "http://vp.test:8000")
    monkeypatch.setenv("TTS_DEFAULT_VOICES__JA", "voicepeak:kou")
    loaded = Settings(_env_file=None)
    reg = TTSRegistry(loaded.TTS_ENGINES, loaded.TTS_DEFAULT_VOICES, engine_types={"voicepeak": VoicePeakEngine})
    assert reg.engine("voicepeak").settings.BASE_URL == "http://vp.test:8000"
    assert reg.default_voice_id("JA", run(_fake_voicepeak_voices())) == "voicepeak:kou"


async def _fake_voicepeak_voices():
    return [TTSVoice("voicepeak", voice, voice, frozenset({"JA"})) for voice in ("maki", "kou")]


def test_no_engine_is_configured_by_default():
    fields = Settings.model_fields
    assert fields["TTS_ENGINES"].default_factory() == {}
    assert fields["TTS_DEFAULT_VOICES"].default_factory() == {}
