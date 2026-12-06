"""VOICEPEAK 引擎的念法：參數說明、給 LLM 的 schema、整理與檢查念法、組合區塊、細調 job 的送出、輪詢、下載與錯誤分類。

The VOICEPEAK engine's reading styles (plan tts_emotion_FEAT_2026-12-06.md §4.1): the catalog, the schema for the
LLM, tidying and checking styles, building blocks, and submitting, polling, downloading and classifying fine-tuned
jobs. VoicePeakService is faked
with httpx.MockTransport; polling never really sleeps.
"""

import asyncio
import json

import httpx
import pytest

from app.core.exceptions import FailureKind
from app.infrastructure.tts.base import TTSAudio, TTSProgress
from app.infrastructure.tts.engines.voicepeak import (
    VoicePeakEngine,
    VoicePeakSegment,
    VoicePeakSettings,
    VoicePeakStyle,
    _Range,
    from_display,
    label_of,
    to_display,
)
from app.infrastructure.tts.errors import TTSEngineError
from app.infrastructure.tts.retry import run_with_retry
from app.infrastructure.tts.sentences import split_sentences
from tests.tts_fakes import wav_bytes

CATALOG = {
    "voicepeak_version": "1.2.23",
    "voices": [
        {"id": "frimomen", "name": "フリモメン", "emotions": ["happy", "angry", "sad", "ochoushimono"]},
        {"id": "maki", "name": "弦巻マキ", "emotions": ["tsukkomi", "amayakashi", "sekkyou", "happy", "teary"]},
        {"id": "kou", "name": "水奈瀬コウ", "emotions": ["genki", "happy", "angry", "sad", "sasayaki"]},
    ],
    "parameters": {
        "speed": {"min": 0.5, "max": 2.0, "default": 1.0, "supported_by": ["speech", "jobs"]},
        "pitch": {"min": -300.0, "max": 300.0, "default": 0.0, "supported_by": ["jobs"]},
        "pause": {"min": 0.5, "max": 2.0, "default": 1.0, "supported_by": ["jobs"]},
        "volume": {"min": 0.0, "max": 2.0, "default": 1.0, "supported_by": ["jobs"]},
    },
    "emotion": {"min": 0.0, "max": 1.0, "default": 0.0},
    "limits": {"block_text_chars": 500, "blocks_per_job": 50},
}

JOB = "df95f478-2021-4b9b-9d0f-5031fa44af76"
TWO = ["もう、何やってるの！", "仕方ないなあ。"]
ONE = TWO[:1]


class JobService:
    """A fake VoicePeakService with jobs: ``states`` are answered to polls in turn, the last one repeats."""

    def __init__(self, states=None, catalog=None):
        self.catalog = CATALOG if catalog is None else catalog
        self.states = list(states or [{"status": "done", "error": None, "progress": None}])
        self.submit = lambda request: httpx.Response(202, json={"job_id": JOB, "status": "queued"})
        self.audio = lambda request: httpx.Response(200, content=wav_bytes())
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/v1/voicepeak/voices":
            return httpx.Response(200, json=self.catalog)
        if path == "/v1/audio/speech":
            return httpx.Response(200, content=wav_bytes())
        if path == "/v1/voicepeak/jobs":
            return self.submit(request)
        if path == f"/v1/voicepeak/jobs/{JOB}":
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            if isinstance(state, BaseException):
                raise state
            if isinstance(state, httpx.Response):
                return state
            return httpx.Response(200, json={"job_id": JOB, **state})
        if path == f"/v1/voicepeak/jobs/{JOB}/audio":
            return self.audio(request)
        return httpx.Response(404, json={"detail": "Not Found"})

    def bodies(self, path: str) -> list[dict]:
        return [json.loads(request.content) for request in self.requests if request.url.path == path]

    def count(self, path: str) -> int:
        return sum(1 for request in self.requests if request.url.path == path)


class FakeClock:
    """A clock that moves forward by each sleep."""

    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def engine_for(service: JobService, clock: FakeClock | None = None, **fields) -> VoicePeakEngine:
    clock = clock or FakeClock()
    settings = VoicePeakSettings.model_validate({"BASE_URL": "http://vp.test:8000", **fields})
    return VoicePeakEngine(
        "voicepeak",
        settings,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(service)),
        sleep=clock.sleep,
        clock=clock,
    )


def run(coro):
    return asyncio.run(coro)


def failure(coro) -> TTSEngineError:
    with pytest.raises(TTSEngineError) as caught:
        run(coro)
    return caught.value


DEFAULTS = {"speed": 1.0, "pitch": 0.0, "pause": 1.0, "volume": 1.0}


def segment(emotions=None, **values) -> VoicePeakSegment:
    return VoicePeakSegment(emotions=emotions or {}, **{**DEFAULTS, **values})


def style(*segments) -> VoicePeakStyle:
    return VoicePeakStyle(tuple(segments), DEFAULTS)


# ---------------------------------------------------------------- 參數說明與控制項


def test_controls_list_the_voices_own_emotions_with_japanese_names():
    controls = run(engine_for(JobService()).style_controls("maki"))
    assert controls["emotions"] == [
        {"id": "tsukkomi", "label": "ツッコミ"},
        {"id": "amayakashi", "label": "甘やかし"},
        {"id": "sekkyou", "label": "説教"},
        {"id": "happy", "label": "喜び"},
        {"id": "teary", "label": "涙声"},
    ]
    assert controls["emotion_range"] == {"min": 0.0, "max": 1.0, "default": 0.0, "step": 0.05}
    assert [item["id"] for item in controls["parameters"]] == ["speed", "pitch", "pause", "volume"]
    assert [item["label"] for item in controls["parameters"]] == ["話速", "ピッチ", "ポーズ", "音量"]
    pitch = controls["parameters"][1]
    assert (pitch["min"], pitch["max"], pitch["default"], pitch["step"]) == (-300.0, 300.0, 0.0, 10.0)


def test_the_speed_starts_from_the_speed_setting():
    controls = run(engine_for(JobService(), SPEED="1.2").style_controls("kou"))
    assert controls["parameters"][0]["default"] == 1.2


def test_an_emotion_without_a_known_name_is_shown_by_its_id():
    assert label_of("nemui") == "nemui"


def test_a_catalog_without_ranges_falls_back_to_the_contract(caplog):
    catalog = {"voices": [{"id": "maki", "name": "弦巻マキ", "emotions": ["happy"]}], "parameters": {"pitch": "?"}}
    controls = run(engine_for(JobService(catalog=catalog)).style_controls("maki"))
    assert controls["parameters"][1]["min"] == -300.0
    assert controls["emotion_range"]["max"] == 1.0
    assert "pitch 範圍看不懂" in caplog.text


def test_a_voice_no_longer_on_the_service_is_a_settings_problem():
    service = JobService()
    engine = engine_for(service)
    error = failure(engine.style_controls("ghost"))
    assert error.kind is FailureKind.CONFIG
    run(engine.style_controls("maki"))
    assert service.count("/v1/voicepeak/voices") == 2, "角色清單應該重新取"


# ---------------------------------------------------------------- 給 LLM 的 schema


def test_the_schema_fixes_the_emotions_of_the_voice_and_the_number_of_sentences():
    schema = run(engine_for(JobService()).style_schema("kou", TWO))
    segments = schema["properties"]["segments"]
    assert (segments["minItems"], segments["maxItems"]) == (2, 2)
    item = segments["items"]
    assert item["additionalProperties"] is False
    assert set(item["required"]) == {"index", "emotions", "speed", "pitch", "pause", "volume"}
    emotions = item["properties"]["emotions"]
    assert emotions["required"] == ["genki", "happy", "angry", "sad", "sasayaki"]
    assert emotions["additionalProperties"] is False
    assert item["properties"]["pitch"] == {"type": "number", "minimum": -300.0, "maximum": 300.0}
    assert item["properties"]["index"]["maximum"] == 1


def test_a_voice_without_emotions_gets_no_emotion_field():
    catalog = {**CATALOG, "voices": [{"id": "plain", "name": "Plain", "emotions": []}]}
    schema = run(engine_for(JobService(catalog=catalog)).style_schema("plain", ["あ。"]))
    assert "emotions" not in schema["properties"]["segments"]["items"]["properties"]


# ---------------------------------------------------------------- 整理 LLM 的回覆


def test_parse_tidies_values_into_range_and_onto_the_steps():
    answer = {
        "segments": [
            {"index": 0, "emotions": {"tsukkomi": 0.63, "happy": 0.0, "teary": 1.4}, "speed": 1.12, "pitch": 37,
             "pause": 0.2, "volume": 1.0},
        ]
    }
    parsed = run(engine_for(JobService()).parse_style("maki", ["あ。"], answer))
    (only,) = parsed.segments
    assert dict(only.emotions) == {"teary": 1.0, "tsukkomi": 0.65}
    assert (only.speed, only.pitch, only.pause, only.volume) == (1.1, 40.0, 0.5, 1.0)


def test_parse_fills_missing_sentences_and_values_with_the_defaults():
    answer = {"segments": [{"index": 1, "emotions": {"genki": 0.5}, "speed": "fast"}]}
    parsed = run(engine_for(JobService(), SPEED="1.2").parse_style("kou", TWO, answer))
    first, second = parsed.segments
    assert first == VoicePeakSegment(emotions={}, speed=1.2, pitch=0.0, pause=1.0, volume=1.0)
    assert dict(second.emotions) == {"genki": 0.5}
    assert second.speed == 1.2


def test_parse_keeps_the_first_answer_for_a_sentence_and_ignores_unknown_ones():
    answer = {
        "segments": [
            {"index": 0, "emotions": {"sad": 0.4}},
            {"index": 0, "emotions": {"angry": 0.9}},
            {"index": 7, "emotions": {"angry": 0.9}},
            {"index": True, "emotions": {"angry": 0.9}},
            {"index": 1, "emotions": {"nemui": 0.9}},
        ]
    }
    first, second = run(engine_for(JobService()).parse_style("kou", TWO, answer)).segments
    assert dict(first.emotions) == {"sad": 0.4}
    assert dict(second.emotions) == {}


@pytest.mark.parametrize(
    "answer",
    [{"segments": "?"}, {}, {"segments": []}, {"segments": [{"index": 5, "emotions": {"sad": 1}}, "x", {"index": True}]}],
)
def test_parse_refuses_an_answer_with_nothing_usable(answer):
    """任何一句都沒有可用內容的回覆不能被當成「照預設念」。"""
    with pytest.raises(ValueError):
        run(engine_for(JobService()).parse_style("kou", TWO, answer))


def test_parse_logs_the_sentences_it_fills_with_defaults(caplog):
    with caplog.at_level("WARNING"):
        parsed = run(engine_for(JobService()).parse_style("kou", TWO, {"segments": [{"index": 1, "emotions": {"sad": 0.4}}]}))
    assert parsed.segments[0] == segment() and dict(parsed.segments[1].emotions) == {"sad": 0.4}
    assert "[0]" in caplog.text


# ---------------------------------------------------------------- 檢查用戶端送來的念法


def test_check_reads_back_its_own_json_and_fills_left_out_parameters():
    engine = engine_for(JobService())
    # Clients send the parameters on the -100～+100 scale: pitch +10 is a tenth of the way to 300, speed -50 is
    # halfway down to 0.5.
    # 用戶端送的參數是 -100～+100 的刻度：音高 +10 是往 300 走十分之一，語速 -50 是往 0.5 走一半。
    data = {"kind": "voicepeak", "segments": [{"emotions": {"tsukkomi": 0.6}, "pitch": 10, "speed": -50}, {}]}
    checked = run(engine.check_style("maki", TWO, data))
    assert checked.segments[0] == segment({"tsukkomi": 0.6}, pitch=30.0, speed=0.75)
    assert checked.segments[1] == segment()
    assert run(engine.check_style("maki", TWO, checked.to_json())) == checked


def test_to_json_shows_the_parameters_on_a_scale_centred_on_the_default():
    shown = style(segment({"happy": 0.2}, speed=0.75, pitch=-150.0, pause=2.0, volume=1.0)).to_json()
    assert shown == {
        "kind": "voicepeak",
        "segments": [{"emotions": {"happy": 0.2}, "speed": -50.0, "pitch": -50.0, "pause": 100.0, "volume": 0.0}],
    }


def test_an_engine_value_survives_the_round_trip_through_the_shown_scale():
    engine = engine_for(JobService())
    tuned = style(segment(speed=0.95, pitch=20.0, pause=1.1, volume=0.35))
    assert run(engine.check_style("maki", ONE, tuned.to_json())).segments == tuned.segments


@pytest.mark.parametrize(
    ("value", "shown"),
    [(1.0, 0.0), (0.5, -100.0), (2.0, 100.0), (0.75, -50.0), (1.5, 50.0), (0.95, -10.0), (1.1, 10.0)],
)
def test_the_shown_scale_puts_the_default_in_the_middle_of_an_uneven_range(value, shown):
    span = _Range(0.5, 2.0, 1.0)
    assert to_display(value, span, 1.0) == shown
    assert from_display(shown, span, 1.0) == value


def test_a_default_at_the_end_of_its_range_leaves_that_side_flat():
    span = _Range(1.0, 2.0, 1.0)
    assert to_display(1.0, span, 1.0) == 0.0
    assert from_display(-60.0, span, 1.0) == 1.0


@pytest.mark.parametrize(
    ("data", "words"),
    [
        ({"kind": "openai", "segments": [{}, {}]}, "格式不對"),
        ({"kind": "voicepeak", "segments": [{}]}, "句數"),
        ({"kind": "voicepeak", "segments": [{}, "x"]}, "第 2 句"),
        ({"kind": "voicepeak", "segments": [{"emotions": {"genki": 0.5}}, {}]}, "沒有「元気」"),
        ({"kind": "voicepeak", "segments": [{"emotions": {"happy": 1.5}}, {}]}, "第 1 句的「喜び」要在 0～1 之間"),
        ({"kind": "voicepeak", "segments": [{"emotions": {"happy": True}}, {}]}, "「喜び」"),
        ({"kind": "voicepeak", "segments": [{}, {"pitch": 400}]}, "第 2 句的「ピッチ」要在 -100～+100 之間"),
        ({"kind": "voicepeak", "segments": [{}, {"speed": True}]}, "第 2 句的「話速」要在 -100～+100 之間"),
    ],
)
def test_check_refuses_what_does_not_fit_instead_of_correcting_it(data, words):
    error = failure(engine_for(JobService()).check_style("maki", TWO, data))
    assert error.kind is FailureKind.REJECTED
    assert error.error_code == "TTS_REJECTED"
    assert words in error.message


# ---------------------------------------------------------------- 給人看的摘要


def test_the_summary_lists_only_what_is_adjusted():
    engine = engine_for(JobService())
    lines = engine.style_summary(
        style(segment({"happy": 0.2, "tsukkomi": 0.6}, speed=1.1, pitch=30.0), segment(), segment(pitch=-20.0))
    )
    # Parameters are shown on the -100～+100 scale as signed whole numbers (pitch -20 is -6.67, shown as -7).
    # 參數以 -100～+100 的刻度顯示成帶正負號的整數（音高 -20 是 -6.67，顯示 -7）。
    assert lines == ["ツッコミ 0.6、喜び 0.2／話速 +10、ピッチ +10", "", "ピッチ -7"]


def test_a_style_knows_whether_it_changes_anything():
    assert style(segment(), segment()).is_default
    assert not style(segment(), segment(volume=1.2)).is_default


# ---------------------------------------------------------------- 走哪條路徑


def test_without_a_style_or_with_a_default_one_simple_synthesis_is_used():
    service = JobService()
    engine = engine_for(service, SPEED="1.2")
    run(engine.synthesize("あ。い。", "maki", "JA"))
    run(engine.synthesize("あ。い。", "maki", "JA", style=VoicePeakStyle((segment(speed=1.2),) * 2, {**DEFAULTS, "speed": 1.2}),
                          sentences=["あ。", "い。"]))
    assert [body["speed"] for body in service.bodies("/v1/audio/speech")] == [1.2, 1.2]
    assert service.count("/v1/voicepeak/jobs") == 0


def test_the_same_new_speed_for_every_sentence_still_uses_simple_synthesis():
    service = JobService()
    run(engine_for(service).synthesize("あ。い。", "maki", "JA", style=style(segment(speed=1.3), segment(speed=1.3)),
                                       sentences=["あ。", "い。"]))
    assert service.bodies("/v1/audio/speech")[0]["speed"] == 1.3
    assert service.count("/v1/voicepeak/jobs") == 0


def test_an_emotion_sends_a_job_and_returns_its_audio():
    service = JobService(states=[
        {"status": "queued", "progress": {"phase": "queued", "jobs_ahead": 2, "estimated_remaining_seconds": 79}},
        {"status": "processing", "progress": None},
        {"status": "done", "progress": None},
    ])
    clock = FakeClock()
    reports: list[TTSProgress] = []

    async def on_progress(report):
        reports.append(report)

    audio = run(engine_for(service, clock).synthesize(
        "".join(TWO), "maki", "JA", style=style(segment({"tsukkomi": 0.6}), segment()), sentences=TWO,
        on_progress=on_progress,
    ))
    assert audio == TTSAudio(data=wav_bytes(), format="wav")
    (body,) = service.bodies("/v1/voicepeak/jobs")
    assert body == {
        "voice": "maki",
        "blocks": [
            {"text": "もう、何やってるの！", "speed": 1.0, "emotions": {"tsukkomi": 0.6}},
            {"text": "仕方ないなあ。", "speed": 1.0},
        ],
    }
    assert service.count(f"/v1/voicepeak/jobs/{JOB}") == 3
    assert clock.sleeps == [3.0, 3.0, 3.0]
    assert reports == [TTSProgress(jobs_ahead=2, remaining_seconds=79)]


def test_adjacent_sentences_read_the_same_way_share_a_block_and_defaults_are_left_out():
    service = JobService()
    sentences = ["あ。", "い。", "う。"]
    loud = segment(volume=1.5, pitch=-20.0)
    run(engine_for(service).synthesize("あ。い。う。", "kou", "JA", style=style(loud, loud, segment()), sentences=sentences))
    (body,) = service.bodies("/v1/voicepeak/jobs")
    assert body["blocks"] == [
        {"text": "あ。い。", "speed": 1.0, "pitch": -20.0, "volume": 1.5},
        {"text": "う。", "speed": 1.0},
    ]


def test_sentences_sharing_a_block_keep_the_space_between_english_sentences():
    """同念法的英文句子併成一塊時，句子之間的空格要留著，否則兩句會被念成一句。"""
    service = JobService()
    text = "Hello. How are you? Bye."
    sentences = split_sentences(text)
    loud = segment(volume=1.5)
    run(engine_for(service).synthesize(text, "kou", "JA", style=style(loud, loud, segment()), sentences=sentences))
    (body,) = service.bodies("/v1/voicepeak/jobs")
    assert [block["text"] for block in body["blocks"]] == ["Hello. How are you?", "Bye."]


def test_a_line_break_always_ends_a_block():
    """區塊文字不放換行（契約沒說可以，VOICEPEAK 的編輯畫面會當成新區塊）：同念法的兩行仍分成兩塊。"""
    service = JobService()
    text = "A: おはよう\nB: 元気。すごい！"
    sentences = split_sentences(text)
    loud = segment(volume=1.5)
    run(engine_for(service).synthesize(text, "kou", "JA", style=style(loud, loud, loud), sentences=sentences))
    (body,) = service.bodies("/v1/voicepeak/jobs")
    assert [block["text"] for block in body["blocks"]] == ["A: おはよう", "B: 元気。すごい！"]


def test_a_block_without_a_comma_or_space_is_cut_hard_at_the_limit():
    service = JobService()
    long = "あ" * 1200 + "。"
    run(engine_for(service).synthesize(long, "kou", "JA", style=style(segment({"genki": 1.0})), sentences=[long]))
    (body,) = service.bodies("/v1/voicepeak/jobs")
    texts = [block["text"] for block in body["blocks"]]
    assert all(len(text) <= 500 for text in texts) and "".join(texts) == long


def test_a_block_longer_than_the_limit_is_cut_after_a_comma():
    service = JobService()
    long = "あ" * 300 + "、" + "い" * 300 + "。"
    run(engine_for(service).synthesize(long, "kou", "JA", style=style(segment({"genki": 1.0})), sentences=[long]))
    (body,) = service.bodies("/v1/voicepeak/jobs")
    assert [len(block["text"]) for block in body["blocks"]] == [301, 301]
    assert all(block["emotions"] == {"genki": 1.0} for block in body["blocks"])


def test_too_many_blocks_are_refused_before_anything_is_sent():
    service = JobService()
    sentences = [f"{i}。" for i in range(51)]
    segments = [segment(pitch=10.0 * (i % 2)) for i in range(51)]
    error = failure(engine_for(service).synthesize("".join(sentences), "kou", "JA", style=style(*segments),
                                                   sentences=sentences))
    assert error.kind is FailureKind.REJECTED
    assert service.count("/v1/voicepeak/jobs") == 0


# ---------------------------------------------------------------- job 的錯誤


def emotional(engine):
    return engine.synthesize("あ。", "kou", "JA", style=style(segment({"genki": 0.5})), sentences=["あ。"])


def test_no_answer_after_submitting_is_an_unknown_outcome_and_never_resent():
    service = JobService()
    service.submit = lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=request))
    engine = engine_for(service)
    error = failure(run_with_retry(engine, lambda: emotional(engine), action="test"))
    assert error.kind is FailureKind.OUTCOME_UNKNOWN
    assert service.count("/v1/voicepeak/jobs") == 1


def test_a_service_that_is_off_before_submitting_is_unreachable():
    service = JobService()
    service.submit = lambda request: (_ for _ in ()).throw(httpx.ConnectError("refused", request=request))
    assert failure(emotional(engine_for(service))).kind is FailureKind.UNREACHABLE


def test_a_lost_connection_while_polling_never_submits_again():
    service = JobService(states=[httpx.ConnectError("refused")])
    engine = engine_for(service)
    error = failure(run_with_retry(engine, lambda: emotional(engine), action="test"))
    assert error.kind is FailureKind.UPSTREAM
    assert JOB in error.message
    assert service.count(f"/v1/voicepeak/jobs/{JOB}") == 5
    assert service.count("/v1/voicepeak/jobs") == 1


def test_a_poll_that_fails_once_is_tried_again():
    service = JobService(states=[httpx.Response(503, text="busy"), {"status": "done"}])
    assert run(emotional(engine_for(service))).format == "wav"


def test_a_job_the_service_forgot_is_an_upstream_failure():
    service = JobService(states=[httpx.Response(404, json={"detail": f"找不到 job {JOB}"})])
    error = failure(emotional(engine_for(service)))
    assert error.kind is FailureKind.UPSTREAM
    assert "重新啟動" in error.message


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        ("[patch] units 對不上", FailureKind.REJECTED),
        ("[verify] 存回的專案內容不符", FailureKind.REJECTED),
        ("[wait_ready] TimeoutError: 30s 內畫面上找不到 ready_indicator.png", FailureKind.UPSTREAM),
        (None, FailureKind.UPSTREAM),
    ],
)
def test_a_failed_job_is_classified_by_the_step_it_stopped_at(error, kind):
    service = JobService(states=[{"status": "failed", "error": error, "progress": None}])
    caught = failure(emotional(engine_for(service)))
    assert caught.kind is kind
    if kind is FailureKind.UPSTREAM:
        assert JOB in caught.message


def test_a_job_running_past_the_job_timeout_is_given_up():
    service = JobService(states=[{"status": "processing", "progress": None}])
    clock = FakeClock()
    error = failure(emotional(engine_for(service, clock, JOB_TIMEOUT="10", JOB_POLL_INTERVAL="3")))
    assert error.kind is FailureKind.TIMEOUT
    assert JOB in error.message
    assert clock.now == 12.0


def test_a_download_that_fails_is_an_upstream_failure():
    service = JobService()
    service.audio = lambda request: httpx.Response(409, json={"detail": "job 狀態為 failed"})
    error = failure(emotional(engine_for(service)))
    assert error.kind is FailureKind.UPSTREAM


def test_a_download_that_fails_once_is_asked_again():
    service = JobService()
    answers = [httpx.Response(500, text="oops"), httpx.Response(200, content=wav_bytes())]
    service.audio = lambda request: answers.pop(0)
    assert run(emotional(engine_for(service))).format == "wav"
    assert service.count(f"/v1/voicepeak/jobs/{JOB}/audio") == 2


@pytest.mark.parametrize("status", [404, 409])
def test_a_download_that_cannot_change_is_not_asked_again(status):
    service = JobService()
    service.audio = lambda request: httpx.Response(status, json={"detail": "no"})
    error = failure(emotional(engine_for(service)))
    assert error.kind is FailureKind.UPSTREAM
    assert f"HTTP {status}" in error.message
    assert service.count(f"/v1/voicepeak/jobs/{JOB}/audio") == 1


@pytest.mark.parametrize("status", ["cancelled", ["done"], None])
def test_a_job_status_nobody_knows_is_an_upstream_failure(status):
    service = JobService(states=[{"status": status, "progress": None}])
    error = failure(emotional(engine_for(service)))
    assert error.kind is FailureKind.UPSTREAM
    assert str(status) in error.message


def test_a_save_step_that_timed_out_offers_synthesis_without_a_style():
    service = JobService(states=[{"status": "failed", "error": "[save] TimeoutError: 存檔逾時", "progress": None}])
    error = failure(emotional(engine_for(service)))
    assert error.kind is FailureKind.REJECTED
    assert "可以改成不帶念法生成" in error.message


@pytest.mark.parametrize("answer", [httpx.Response(202, json={}), httpx.Response(202, text="queued")])
def test_a_submission_without_a_job_id_is_an_unknown_outcome(answer):
    service = JobService()
    service.submit = lambda request: answer
    assert failure(emotional(engine_for(service))).kind is FailureKind.OUTCOME_UNKNOWN


def test_a_failing_progress_callback_does_not_stop_the_job(caplog):
    service = JobService(states=[{"status": "queued", "progress": {"jobs_ahead": 1}}, {"status": "done"}])

    async def broken(report):
        raise RuntimeError("telegram down")

    audio = run(engine_for(service).synthesize("あ。", "kou", "JA", style=style(segment({"sad": 0.3})),
                                               sentences=["あ。"], on_progress=broken))
    assert audio.format == "wav"
    assert "進度回調失敗" in caplog.text


@pytest.mark.parametrize(
    ("loc", "kind"),
    [
        (["body"], FailureKind.CONFIG),
        (["body", "blocks", 0, "emotions"], FailureKind.CONFIG),
        (["body", "blocks", 0, "text"], FailureKind.REJECTED),
    ],
)
def test_a_refused_job_is_a_settings_problem_unless_the_text_is_at_fault(loc, kind):
    service = JobService()
    service.submit = lambda request: httpx.Response(422, json={"detail": [{"loc": loc, "msg": "bad"}]})
    engine = engine_for(service)
    assert failure(emotional(engine)).kind is kind
    if kind is FailureKind.CONFIG:
        run(engine.list_voices())
        assert service.count("/v1/voicepeak/voices") == 2, "情緒或範圍可能變了，角色清單應該重新取"


def test_the_deadline_covers_a_whole_job():
    engine = engine_for(JobService(), TIMEOUT="100", JOB_TIMEOUT="600")
    assert engine.retry_policy().deadline > 20 + 600 + 10 + 30
    assert engine_for(JobService()).retry_policy().deadline <= 690, "前端 synthesizeTts 只等 700 秒，要留時間轉 mp3"


@pytest.mark.parametrize("interval", ["1", "11"])
def test_the_poll_interval_stays_within_what_the_contract_suggests(interval):
    with pytest.raises(ValueError):
        VoicePeakSettings.model_validate({"BASE_URL": "http://vp.test", "JOB_POLL_INTERVAL": interval})
