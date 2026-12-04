"""TTS 引擎層：VoicePeak 引擎的錯誤分類、registry 的設定與自動發現、重試政策、共用型別。

The TTS engine layer: how the VoicePeak engine classifies failures, how the registry reads settings and finds
engines, the retry policy, and the shared types. No request reaches a real service: VoicePeakService is faked with
httpx.MockTransport.
"""

import asyncio
import json
import logging

import httpx
import pytest

from app.core.config import Settings
from app.core.exceptions import FailureKind, OutboundError
from app.infrastructure.outbound.failure import RetryPolicy
from app.infrastructure.tts.base import EngineSettings, TTSAudio, TTSEngine, VoiceRef
from app.infrastructure.tts.engines.voicepeak import VoicePeakEngine, VoicePeakSettings
from app.infrastructure.tts.errors import HTTP_STATUS, TTSEngineError, TTSError
from app.infrastructure.tts.registry import EngineStatus, TTSRegistry, discover_engine_types
from app.infrastructure.tts.retry import run_with_retry
from tests.tts_fakes import DownEngine, FakeEngine, unreachable, wav_bytes

CATALOG = {
    "voicepeak_version": "1.2.23",
    "voices": [
        {"id": "frimomen", "name": "フリモメン", "name_en": "Frimomen", "emotions": []},
        {"id": "maki", "name": "弦巻マキ", "name_en": "Tsurumaki Maki", "emotions": []},
        {"id": "kou", "name": "水奈瀬コウ", "name_en": "Minase Kou", "emotions": []},
    ],
}


class FakeService:
    """A fake VoicePeakService: answers by path, records each request."""

    def __init__(self, speech=None, voices=None):
        self.speech = speech or (lambda request: httpx.Response(200, content=wav_bytes()))
        self.voices = voices or (lambda request: httpx.Response(200, json=CATALOG))
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/v1/audio/speech":
            return self.speech(request)
        if request.url.path == "/v1/voicepeak/voices":
            return self.voices(request)
        return httpx.Response(404, json={"detail": "Not Found"})

    def count(self, path: str) -> int:
        return sum(1 for request in self.requests if request.url.path == path)


def engine_for(service: FakeService, **fields) -> VoicePeakEngine:
    settings = VoicePeakSettings.model_validate({"BASE_URL": "http://vp.test:8000", **fields})
    return VoicePeakEngine("voicepeak", settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(service)))


def run(coro):
    return asyncio.run(coro)


def raising(exception):
    def handler(request):
        raise exception

    return handler


def failure(engine: VoicePeakEngine, coro) -> TTSEngineError:
    with pytest.raises(TTSEngineError) as caught:
        run(coro)
    return caught.value


# ---------------------------------------------------------------- VoicePeak 引擎：成功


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


def test_the_voice_list_waits_briefly_but_synthesis_waits_for_the_queue():
    """角色清單不排隊，10 秒沒回就是卡住；合成要涵蓋排隊，用 TIMEOUT（預設 600 秒，契約建議的下限）。"""
    service = FakeService()
    engine = engine_for(service)
    run(engine.list_voices())
    run(engine.synthesize("テスト", "maki", "JA"))
    voices_request, speech_request = service.requests
    assert voices_request.extensions["timeout"]["read"] == 10.0
    assert speech_request.extensions["timeout"]["read"] == 600.0


def test_languages_setting_overrides_the_default():
    engine = engine_for(FakeService(), LANGUAGES="ja, en")
    assert engine.languages == frozenset({"JA", "EN"})
    assert run(engine.list_voices())[0].languages == frozenset({"JA", "EN"})


def test_the_deadline_covers_the_read_timeout_plus_every_retry():
    """總時限要比「真正送到的那一次」的讀取逾時長，加上前面連不上的幾次與退避，才不會把它切掉。"""
    engine = engine_for(FakeService(), TIMEOUT="100")
    policy = engine.retry_policy()
    assert policy.attempts == 3
    # 連不上的兩次各 5 秒、退避 1 + 2 秒
    assert policy.deadline > 100 + 2 * 5 + 1 + 2


def test_only_a_connection_that_never_opened_is_retried():
    assert engine_for(FakeService()).retry_policy().retry_on == frozenset({FailureKind.UNREACHABLE})


def test_requests_go_to_the_base_url():
    service = FakeService()
    engine = engine_for(service)
    run(engine.synthesize("テスト", "maki", "JA"))
    assert str(service.requests[0].url) == "http://vp.test:8000/v1/audio/speech"


# ---------------------------------------------------------------- VoicePeak 引擎：失敗


def test_a_failed_voice_list_is_not_cached():
    calls = []

    def voices(request):
        calls.append(request)
        return httpx.Response(500) if len(calls) == 1 else httpx.Response(200, json=CATALOG)

    engine = engine_for(FakeService(voices=voices))
    assert failure(engine, engine.list_voices()).kind is FailureKind.UPSTREAM
    assert len(run(engine.list_voices())) == 3


def test_an_empty_voice_list_is_an_error_and_not_cached():
    """服務啟動到一半會回空清單；快取起來的話，到重啟前所有語言都變成「不支援」。"""
    answers = [{"voices": []}, CATALOG]
    service = FakeService(voices=lambda request: httpx.Response(200, json=answers.pop(0)))
    engine = engine_for(service)
    assert failure(engine, engine.list_voices()).kind is FailureKind.UPSTREAM
    assert len(run(engine.list_voices())) == 3
    assert service.count("/v1/voicepeak/voices") == 2


def test_an_unreadable_voice_list_is_logged_with_the_body(caplog):
    engine = engine_for(FakeService(voices=lambda request: httpx.Response(200, json={"oops": 1})))
    with caplog.at_level(logging.WARNING):
        assert failure(engine, engine.list_voices()).kind is FailureKind.UPSTREAM
    assert "oops" in caplog.text


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (400, {"detail": "沒有可發音的文字"}, FailureKind.REJECTED),
        (422, {"detail": [{"loc": ["body", "input"], "msg": "too long"}]}, FailureKind.REJECTED),
        (422, {"detail": "x"}, FailureKind.REJECTED),
        (422, {"detail": [{"loc": ["body", "speed"], "msg": "too fast"}]}, FailureKind.CONFIG),
        (422, {"detail": [{"loc": ["body", "voice"], "msg": "bad voice"}]}, FailureKind.CONFIG),
        (401, {"detail": "x"}, FailureKind.CONFIG),
        (404, {"detail": "x"}, FailureKind.CONFIG),
        (429, {"detail": "x"}, FailureKind.RATE_LIMITED),
        (500, {"detail": "x"}, FailureKind.UPSTREAM),
        (503, {"detail": "x"}, FailureKind.UPSTREAM),
    ],
)
def test_status_codes_are_classified(status, body, kind):
    engine = engine_for(FakeService(speech=lambda request: httpx.Response(status, json=body)))
    error = failure(engine, engine.synthesize("テスト", "maki", "JA"))
    assert error.kind is kind
    assert error.error_code == f"TTS_{kind.name}"
    assert error.engine_id == "voicepeak"


def test_rejected_text_shows_the_service_reason():
    detail = "沒有可發音的文字（只有空白、標點或符號）"
    engine = engine_for(FakeService(speech=lambda request: httpx.Response(400, json={"detail": detail})))
    error = failure(engine, engine.synthesize("。。", "maki", "JA"))
    assert error.message == f"這段文字念不了：{detail}"
    assert error.status_code == 422


def test_a_voice_the_service_no_longer_has_refreshes_the_voice_list():
    """角色不在了（服務升級）：不是「文字念不了」，而且要丟掉快取，下次重新取清單。"""
    body = {"detail": [{"loc": ["body", "voice"], "msg": "Input should be 'frimomen' or 'kou'"}]}
    service = FakeService(speech=lambda request: httpx.Response(422, json=body))
    engine = engine_for(service)
    run(engine.list_voices())
    error = failure(engine, engine.synthesize("テスト", "maki", "JA"))
    assert "念不了" not in error.message
    assert "重新選擇角色" in error.message
    run(engine.list_voices())
    assert service.count("/v1/voicepeak/voices") == 2


def test_a_server_error_names_the_job_so_it_can_be_found_on_the_service():
    detail = "CLI 結束碼 1: license error (job_id=50c68e7f-82bb-46dc-9a48-46586ae69828)"
    engine = engine_for(FakeService(speech=lambda request: httpx.Response(500, json={"detail": detail})))
    error = failure(engine, engine.synthesize("テスト", "maki", "JA"))
    assert "job_id=50c68e7f-82bb-46dc-9a48-46586ae69828" in error.message


def test_a_settings_error_from_the_service_is_logged_as_an_error(caplog):
    engine = engine_for(FakeService(speech=lambda request: httpx.Response(404, json={"detail": "Not Found"})))
    with caplog.at_level(logging.WARNING):
        failure(engine, engine.synthesize("テスト", "maki", "JA"))
    (record,) = [r for r in caplog.records if r.name.endswith("voicepeak")]
    assert record.levelno == logging.ERROR
    assert "POST /v1/audio/speech" in record.getMessage()


def test_a_reply_that_is_not_a_wav_is_the_service_fault():
    engine = engine_for(FakeService(speech=lambda request: httpx.Response(200, content=b"<html>proxy</html>")))
    assert failure(engine, engine.synthesize("テスト", "maki", "JA")).kind is FailureKind.UPSTREAM


@pytest.mark.parametrize(
    ("exception", "kind"),
    [
        (httpx.ConnectError("refused"), FailureKind.UNREACHABLE),
        (httpx.ConnectTimeout("slow connect"), FailureKind.UNREACHABLE),
        (httpx.PoolTimeout("pool full"), FailureKind.UPSTREAM),
        (httpx.ReadTimeout("queued"), FailureKind.TIMEOUT),
        (httpx.RemoteProtocolError("dropped"), FailureKind.UPSTREAM),
        (httpx.ReadError("reset"), FailureKind.UPSTREAM),
    ],
)
def test_transport_failures_are_classified(exception, kind):
    engine = engine_for(FakeService(speech=raising(exception)))
    assert failure(engine, engine.synthesize("テスト", "maki", "JA")).kind is kind


@pytest.mark.parametrize(
    ("exception", "requests"),
    [(httpx.ConnectError("refused"), 3), (httpx.ReadTimeout("queued"), 1), (httpx.RemoteProtocolError("dropped"), 1)],
)
def test_only_a_request_that_never_arrived_is_sent_again(monkeypatch, exception, requests):
    """契約：重送會多排一次合成，所以只有沒送到的請求才重送（引擎的分類加上它的重試政策一起測）。"""

    async def no_sleep(seconds):
        return None

    monkeypatch.setattr("app.infrastructure.outbound.calls._sleep", no_sleep)
    service = FakeService(speech=raising(exception))
    engine = engine_for(service)
    with pytest.raises(TTSEngineError):
        run(run_with_retry(engine, lambda: engine.synthesize("テスト", "maki", "JA"), action="synthesize"))
    assert service.count("/v1/audio/speech") == requests


# ---------------------------------------------------------------- 設定


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"BASE_URL": "vp.test:8000"},
        {"BASE_URL": "http://"},
        {"BASE_URL": "http://x", "SPEED": "3"},
        {"BASE_URL": "http://x", "TIMEOUT": "0"},
    ],
)
def test_bad_settings_are_refused(fields):
    with pytest.raises(ValueError):
        VoicePeakSettings.model_validate(fields)


def test_unknown_setting_fields_are_refused():
    """打錯字（例如 BASEURL）要被回報，不能默默忽略。"""
    with pytest.raises(ValueError):
        VoicePeakSettings.model_validate({"BASE_URL": "http://x", "BASEURL": "http://y"})


def test_settings_are_immutable():
    settings = VoicePeakSettings.model_validate({"BASE_URL": "http://x"})
    with pytest.raises(ValueError):
        settings.TIMEOUT = 1  # type: ignore[misc]


def test_unknown_language_codes_are_refused():
    with pytest.raises(ValueError):
        EngineSettings.model_validate({"LANGUAGES": "JA,KR"})


def test_an_engine_refuses_settings_of_another_engine():
    with pytest.raises(TypeError):
        VoicePeakEngine("voicepeak", EngineSettings())


def test_an_engine_that_reads_no_language_is_refused():
    class Mute(FakeEngine):
        DEFAULT_LANGUAGES = frozenset()

    with pytest.raises(ValueError):
        Mute("mute", EngineSettings())


# ---------------------------------------------------------------- 共用型別


@pytest.mark.parametrize(
    ("value", "engine_id", "voice_id"),
    [("voicepeak:maki", "voicepeak", "maki"), (" VoicePeak:Maki ", "voicepeak", "Maki"), ("openai:alloy:2", "openai", "alloy:2")],
)
def test_voice_ref_lowercases_only_the_engine(value, engine_id, voice_id):
    ref = VoiceRef.parse(value)
    assert (ref.engine_id, ref.voice_id) == (engine_id, voice_id)
    assert str(ref) == f"{engine_id}:{voice_id}"


@pytest.mark.parametrize("value", ["maki", ":maki", "voicepeak:", "  "])
def test_malformed_voice_refs_are_refused(value):
    with pytest.raises(ValueError):
        VoiceRef.parse(value)


def test_every_failure_kind_has_a_status_and_its_own_error_code():
    """引擎錯誤是共用層裡的 TTS 服務：代碼是 TTS_<類型>，狀態碼照 HTTP_STATUS（計畫書 D7）。"""
    assert set(HTTP_STATUS) == set(FailureKind)
    for kind in FailureKind:
        error = TTSEngineError("x", kind=kind)
        assert (error.error_code, error.status_code) == (f"TTS_{kind.name}", HTTP_STATUS[kind])
        assert error.retryable is kind.retryable
    assert isinstance(error, OutboundError)
    assert isinstance(error, TTSError)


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


@pytest.fixture
def no_sleep(monkeypatch):
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr("app.infrastructure.outbound.calls._sleep", sleep)
    return sleeps


RETRY_UNREACHABLE = RetryPolicy(attempts=3, base_delay=1.0, retry_on=frozenset({FailureKind.UNREACHABLE}), deadline=10)


def engine_with(policy: RetryPolicy = RETRY_UNREACHABLE) -> FakeEngine:
    """A fake engine whose retry policy is ``policy``."""
    engine = FakeEngine("fake", EngineSettings())
    engine.retry_policy = lambda: policy
    return engine


def test_retry_until_success_and_report_each_retry(no_sleep):
    progress = []

    async def on_retry(attempt, total):
        progress.append((attempt, total))

    operation, calls = failing_then([unreachable(), unreachable(), "ok"])
    assert run(run_with_retry(engine_with(), operation, action="synthesize", on_retry=on_retry)) == "ok"
    assert len(calls) == 3
    assert progress == [(2, 3), (3, 3)]
    assert no_sleep == [1.0, 2.0]


def test_the_last_failure_is_raised_and_logged_when_retries_run_out(no_sleep, caplog):
    last = TTSEngineError("連不上語音服務（FAKE），可能沒開機", kind=FailureKind.UNREACHABLE)
    operation, calls = failing_then([unreachable(), unreachable(), last])
    with caplog.at_level(logging.ERROR), pytest.raises(TTSEngineError) as caught:
        run(run_with_retry(engine_with(), operation, action="synthesize"))
    assert caught.value.__cause__ is last
    assert (caught.value.kind, caught.value.message) == (FailureKind.UNREACHABLE, last.message)
    assert caught.value.error_code == "TTS_UNREACHABLE"
    assert caught.value.engine_id == "fake"
    assert len(calls) == 3
    assert "service=TTS fake" in caplog.text
    assert "放棄" in caplog.text


def test_kinds_outside_the_policy_are_not_retried():
    rejected = TTSEngineError("bad text", kind=FailureKind.REJECTED)
    operation, calls = failing_then([rejected, "never"])
    with pytest.raises(TTSEngineError) as caught:
        run(run_with_retry(engine_with(), operation, action="synthesize"))
    assert caught.value.__cause__ is rejected
    assert (caught.value.kind, caught.value.message) == (FailureKind.REJECTED, "bad text")
    assert len(calls) == 1


def test_the_deadline_stops_a_slow_attempt():
    async def slow():
        await asyncio.sleep(5)

    policy = RetryPolicy(attempts=3, base_delay=1.0, retry_on=frozenset({FailureKind.UNREACHABLE}), deadline=0.05)
    with pytest.raises(TTSEngineError) as caught:
        run(run_with_retry(engine_with(policy), slow, action="synthesize"))
    assert caught.value.kind is FailureKind.TIMEOUT
    assert caught.value.engine_id == "fake"
    assert caught.value.message == "語音服務（FAKE）超過 0.05 秒沒有完成，可能正在排隊，請過一兩分鐘再試"


def test_no_retry_waits_past_the_deadline(no_sleep):
    """總時限是所有嘗試共用的：退避等待會超過總時限時就不再等，直接以這次的失敗結束。"""
    operation, calls = failing_then([unreachable(), "late"])
    policy = RetryPolicy(attempts=2, base_delay=1.0, retry_on=frozenset({FailureKind.UNREACHABLE}), deadline=0.05)
    with pytest.raises(TTSEngineError) as caught:
        run(run_with_retry(engine_with(policy), operation, action="synthesize"))
    assert caught.value.kind is FailureKind.UNREACHABLE
    assert len(calls) == 1
    assert no_sleep == []


def test_a_timeout_raised_by_the_operation_itself_is_not_the_deadline():
    async def operation():
        raise TimeoutError("socket timeout inside the engine")

    with pytest.raises(TimeoutError, match="socket timeout"):
        run(run_with_retry(engine_with(), operation, action="synthesize"))


def test_a_failing_progress_callback_does_not_stop_the_retry(no_sleep, caplog):
    async def broken(attempt, total):
        raise RuntimeError("message deleted")

    operation, _ = failing_then([unreachable(), "ok"])
    with caplog.at_level(logging.WARNING):
        assert run(run_with_retry(engine_with(), operation, action="synthesize", on_retry=broken)) == "ok"
    assert "回報重試進度時出錯" in caplog.text


# ---------------------------------------------------------------- registry


class EnglishEngine(FakeEngine):
    DEFAULT_LANGUAGES = frozenset({"EN"})
    VOICES = (("alloy", "Alloy"), ("Coral", "Coral"))


def registry(engines, defaults=None, **kwargs):
    types = {"fake": EnglishEngine, "down": DownEngine, "voicepeak": VoicePeakEngine}
    return TTSRegistry(engines, defaults or {}, engine_types=types, **kwargs)


def test_discovery_finds_voicepeak_by_its_module_name():
    types, broken = discover_engine_types()
    assert types["voicepeak"] is VoicePeakEngine
    assert broken == {}


def test_every_discovered_engine_builds_from_its_own_settings():
    """契約測試：engines/ 底下找到的每一種引擎，都能用它自己的設定模型建立，而且宣告了能念的語言。"""
    types, _ = discover_engine_types()
    required = {"voicepeak": {"BASE_URL": "http://x"}}
    for engine_type, engine_class in types.items():
        settings = engine_class.SETTINGS.model_validate(required.get(engine_type, {}))
        engine = engine_class(engine_type, settings)
        assert engine.languages
        assert engine.retry_policy().deadline > 0
        assert all(kind.retryable for kind in engine.retry_policy().retry_on)


def test_the_type_defaults_to_the_id_and_ids_are_case_insensitive():
    reg = registry({"VoicePeak": {"base_url": "http://vp.test"}})
    assert isinstance(reg.engine("VOICEPEAK"), VoicePeakEngine)
    assert reg.statuses == [EngineStatus("voicepeak", "voicepeak")]
    assert reg.statuses[0].available


def test_type_lets_two_groups_share_one_engine_module():
    reg = registry({"voicepeak": {"BASE_URL": "http://a"}, "spare": {"TYPE": "voicepeak", "BASE_URL": "http://b"}})
    assert reg.engine("spare").settings.BASE_URL == "http://b"
    assert reg.engine("voicepeak").settings.BASE_URL == "http://a"


def test_the_same_id_twice_keeps_the_first():
    reg = registry({"fake": {}, "FAKE": {"LANGUAGES": "ZH"}})
    assert reg.engine("fake").languages == frozenset({"EN"})
    assert "重複" in reg.statuses[1].reason


def test_a_bad_group_is_disabled_and_the_others_keep_working(caplog):
    with caplog.at_level(logging.ERROR):
        reg = registry({"voicepeak": {"BASE_URL": "nope"}, "fake": {}})
    assert reg.engine("voicepeak") is None
    assert reg.engine("fake") is not None
    status = next(s for s in reg.statuses if s.engine_id == "voicepeak")
    assert not status.available
    assert "BASE_URL" in status.reason
    assert [s.engine_id for s in reg.misconfigured()] == ["voicepeak"]
    assert "voicepeak" in caplog.text


def test_an_engine_whose_constructor_fails_does_not_take_the_others_down(caplog):
    class Broken(FakeEngine):
        def __init__(self, engine_id, settings):
            raise RuntimeError("cannot open device")

    with caplog.at_level(logging.ERROR):
        reg = TTSRegistry({"broken": {}, "fake": {}}, {}, engine_types={"broken": Broken, "fake": FakeEngine})
    assert reg.engine("broken") is None
    assert reg.engine("fake") is not None
    assert "cannot open device" in reg.statuses[0].reason


@pytest.mark.parametrize(
    ("engines", "reason"),
    [
        ({"nothing": {}}, "沒有 nothing 這種引擎"),
        ({"fake": "x"}, "TTS_ENGINES__FAKE__"),
        ({"9bad": {}}, "ID 只能"),
    ],
)
def test_reasons_an_engine_is_not_enabled(engines, reason):
    (status,) = registry(engines).statuses
    assert not status.available
    assert reason in status.reason


def test_an_engine_turned_off_is_not_a_misconfiguration(caplog):
    with caplog.at_level(logging.INFO):
        reg = registry({"fake": {"ENABLED": "false"}})
    (status,) = reg.statuses
    assert status.disabled and not status.available
    assert reg.misconfigured() == []
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_module_that_fails_to_import_is_reported():
    reg = TTSRegistry({"broken": {}}, {}, engine_types={}, broken_types={"broken": "模組載入失敗：SyntaxError"})
    (status,) = reg.statuses
    assert status.reason == "模組載入失敗：SyntaxError"


def test_setting_the_top_level_directly_is_ignored_with_an_error(caplog):
    with caplog.at_level(logging.ERROR):
        reg = registry("voicepeak")
    assert reg.statuses == []
    assert "TTS_ENGINES 不應直接設值" in caplog.text


def test_voices_are_filtered_by_language_and_starred_ones_come_last():
    """沒標星號的在前（左）、標星號的在後（右）；預設角色是第一個標星號的。"""
    reg = registry({"fake": {"LANGUAGES": "EN,ZH"}}, {"en": "fake:Coral"})
    voices = run(reg.voices("EN"))
    assert [voice.full_id for voice in voices] == ["fake:alloy", "fake:Coral"]
    assert reg.starred_voice_ids("EN", voices) == ["fake:Coral"]
    assert reg.default_voice_id("EN", voices) == "fake:Coral"
    assert run(reg.voices("JA")) == []
    assert reg.languages() == frozenset({"EN", "ZH"})


def test_several_starred_voices_keep_the_configured_order():
    class Trio(EnglishEngine):
        VOICES = (("alloy", "Alloy"), ("Coral", "Coral"), ("echo", "Echo"))

    reg = TTSRegistry({"fake": {}}, {"EN": " fake:echo , fake:alloy ,fake:echo"}, engine_types={"fake": Trio})
    voices = run(reg.voices("EN"))
    assert [voice.full_id for voice in voices] == ["fake:Coral", "fake:echo", "fake:alloy"]
    assert reg.starred_voice_ids("EN", voices) == ["fake:echo", "fake:alloy"]
    assert reg.default_voice_id("EN", voices) == "fake:echo"


def test_without_stars_the_engine_order_is_kept_and_the_first_is_the_default():
    reg = registry({"fake": {}})
    voices = run(reg.voices("EN"))
    assert [voice.full_id for voice in voices] == ["fake:alloy", "fake:Coral"]
    assert reg.starred_voice_ids("EN", voices) == []
    assert reg.default_voice_id("EN", voices) == "fake:alloy"
    # 順序換過也是同一個答案：只有設定裡寫的角色才標星號
    assert reg.default_voice_id("EN", list(reversed(voices))) == "fake:Coral"


def test_the_default_voice_id_keeps_its_case():
    """角色 ID 是引擎自己的，大小寫要保留；只有引擎 ID 不分大小寫。"""
    reg = registry({"fake": {}}, {"EN": "FAKE:Coral"})
    assert reg.default_voice_id("EN", run(reg.voices("EN"))) == "fake:Coral"


def test_an_unknown_default_voice_falls_back_to_the_first_and_is_logged_once(caplog):
    reg = registry({"fake": {}}, {"EN": "fake:nobody"})
    voices = run(reg.voices("EN"))
    with caplog.at_level(logging.WARNING):
        assert reg.default_voice_id("EN", voices) == "fake:alloy"
        reg.default_voice_id("EN", voices)
    assert caplog.text.count("TTS_DEFAULT_VOICES__EN") <= 1


@pytest.mark.parametrize("defaults", [{"KR": "fake:alloy"}, {"EN": "alloy"}])
def test_bad_default_voices_are_reported_when_the_registry_is_built(defaults, caplog):
    with caplog.at_level(logging.ERROR):
        registry({"fake": {}}, defaults)
    assert "TTS_DEFAULT_VOICES" in caplog.text


def test_an_engine_that_is_down_does_not_hide_the_others():
    reg = registry({"fake": {}, "down": {"LANGUAGES": "EN"}})
    voices, failures = run(reg.voices_with_failures("EN"))
    assert [voice.full_id for voice in voices] == ["fake:alloy", "fake:Coral"]
    assert failures["down"].kind is FailureKind.UNREACHABLE
    assert [voice.full_id for voice in run(reg.voices("EN"))] == ["fake:alloy", "fake:Coral"]


def test_when_every_engine_is_down_the_failure_is_raised():
    """服務沒開不能被誤當成「沒有角色能念這個語言」。"""
    reg = registry({"down": {}})
    with pytest.raises(TTSEngineError) as caught:
        run(reg.voices("JA"))
    assert caught.value.kind is FailureKind.UNREACHABLE


def test_find_voice_by_full_id():
    reg = registry({"fake": {}})
    assert run(reg.find_voice("fake:Coral")).name == "Coral"
    assert run(reg.find_voice("FAKE:Coral")).name == "Coral"
    assert run(reg.find_voice("fake:coral")) is None
    assert run(reg.find_voice("other:Coral")) is None
    assert run(reg.find_voice("fake")) is None


def test_the_settings_are_nested_from_the_environment(monkeypatch):
    monkeypatch.setenv("TTS_ENGINES__VOICEPEAK__BASE_URL", "http://vp.test:8000")
    monkeypatch.setenv("TTS_DEFAULT_VOICES__JA", "voicepeak:kou")
    loaded = Settings(_env_file=None)
    service = FakeService()
    reg = TTSRegistry(
        loaded.TTS_ENGINES, loaded.TTS_DEFAULT_VOICES,
        engine_types={"voicepeak": VoicePeakEngine},
        engine_kwargs={"voicepeak": {"http_client": httpx.AsyncClient(transport=httpx.MockTransport(service))}},
    )
    assert reg.engine("voicepeak").settings.BASE_URL == "http://vp.test:8000"
    voices = run(reg.voices("JA"))
    assert voices[-1].full_id == "voicepeak:kou"
    assert reg.default_voice_id("JA", voices) == "voicepeak:kou"


def test_no_engine_is_configured_by_default():
    fields = Settings.model_fields
    assert fields["TTS_ENGINES"].default_factory() == {}
    assert fields["TTS_DEFAULT_VOICES"].default_factory() == {}


def test_the_fake_engine_follows_the_engine_contract():
    assert issubclass(FakeEngine, TTSEngine)
