"""AI 語音的卡片層、合成服務、轉檔與 API（tts_voicepeak 計畫書 P2）。

What each card position reads aloud and in which language, the synthesis service (voice choice, retry, staging,
speaker and avatar), the mp3 conversion of synthesized speech, and the endpoints under
``/handlers/{handler}/notes/{note_id}/tts`` and ``/tts/voices``. Engines are fakes; Anki is the in-memory fake of the
note-action tests; ffmpeg is replaced.
"""

import json
from unittest import mock

import pytest

from app.core.config import settings
from app.core.exceptions import (
    AnkiFieldCorruptedError,
    JsonItemChangedError,
    MediaConverterUnavailableError,
    MediaConvertFailedError,
    MediaTooLargeError,
)
from app.infrastructure.ffmpeg.client import FfmpegError
from app.core.exceptions import FailureKind
from app.infrastructure.tts.errors import TTSEngineError, TTSNotSupportedError, TTSNoTextError
from app.services import media_service, tts_service
from app.services.media_service import MAX_MEDIA_BYTES, MediaService
from app.services.media_staging import MediaStaging
from app.services.task_handlers.registry import handler_registry
from app.services.task_handlers.shared.field_language import guess_language, guess_locale, language_of_locale
from app.services.task_handlers.shared.tts_source import TTSSource, plain_text
from tests.test_media_upload import FakeConverter
from tests.test_note_actions_api import _coach, _error, _trilingual, avatars, client, staging  # noqa: F401
from tests.test_note_service import _model_note, _run
from app.infrastructure.tts.engines.voicepeak import VoicePeakEngine
from tests.tts_fakes import FakeEngine, fake_registry, wav_bytes


def source(note_type: str, field_name: str, index: str = "none", **values: str) -> TTSSource:
    note = _model_note(1, note_type, **values)
    handler = handler_registry.handler_for_note_type(note_type)
    found = tts_service.source_for(handler, field_name, index, note.fields, note_type=note_type)
    assert found.note_type == note_type
    return TTSSource(found.text, found.language)


# ---------------------------------------------------------------- 卡片：要念什麼


def test_expression_master_reads_the_reorganized_expression():
    values = {"Reorganized_Expression": "今日は<b>暑い</b>ですね", "Correct_Answer": "x"}
    assert source("Expression_Master_Dark", "Answer_Audios", **values) == TTSSource("今日は暑いですね", "JA")


def test_expression_master_falls_back_to_the_correct_answer():
    assert source("Expression_Master_Dark", "Answer_Audios", Correct_Answer="It's hot today.") == TTSSource("It's hot today.", "EN")


def test_expression_micro_reads_the_target_phrase():
    assert source("Expression_Micro_Dark", "Phrase_Audios", Target_Phrase="お疲れ様") == TTSSource("お疲れ様", "JA")


def test_expression_with_nothing_to_read():
    with pytest.raises(TTSNoTextError):
        source("Expression_Master_Dark", "Answer_Audios")


def test_coach_prompt_and_references_use_the_target_language():
    refs = json.dumps([{"content": "はじめまして"}, {"content": "よろしく<b>お願い</b>します"}])
    values = {"Prompt": "自己紹介して", "References": refs, "Target_Language": "ja-JP"}
    assert source("Speaking_Coach_Dark", "Prompt_Audios", **values) == TTSSource("自己紹介して", "JA")
    assert source("Speaking_Coach_Dark", "References", "0", **values).text == "はじめまして"
    assert source("Speaking_Coach_Dark", "References", "none", **values).text == "よろしくお願いします"


def test_coach_in_a_language_without_ai_voice_says_which():
    with pytest.raises(TTSNotSupportedError) as caught:
        source("Speaking_Coach_Dark", "Prompt_Audios", Prompt="Hola", Target_Language="es-ES")
    assert caught.value.message == "這張卡片的語言是 es-ES，還不支援 AI 語音。"


@pytest.mark.parametrize(("text", "language"), [("自己紹介をしてください", "JA"), ("Introduce yourself", "EN")])
def test_coach_without_a_target_language_guesses_it_from_the_text(text, language):
    """既有的口說教練卡幾乎都沒填 Target_Language（正式機 63 張裡 62 張）：從文字判斷，日文卡照樣能用。"""
    assert source("Speaking_Coach_Dark", "Prompt_Audios", Prompt=text, Target_Language="") == TTSSource(text, language)


def test_a_reference_that_is_gone():
    with pytest.raises(JsonItemChangedError):
        source("Speaking_Coach_Dark", "References", "5", References=json.dumps([{"content": "a"}]), Target_Language="ja-JP")


def test_a_reference_that_is_not_an_object():
    with pytest.raises(AnkiFieldCorruptedError):
        source("Speaking_Coach_Dark", "References", "0", References=json.dumps(["just text"]), Target_Language="ja-JP")


def test_a_blank_reference():
    with pytest.raises(TTSNoTextError):
        source("Speaking_Coach_Dark", "References", "0", References=json.dumps([{"content": " "}]), Target_Language="ja-JP")


def test_trilingual_reads_the_answer_in_the_field_language():
    refs = json.dumps([{"content": "Nice to meet you."}])
    assert source("Speaking_Trilingual_Dark", "References_EN", "0", References_EN=refs) == TTSSource("Nice to meet you.", "EN")


@pytest.mark.parametrize(
    ("note_type", "field_name"),
    [
        ("Speaking_Trilingual_Dark", "Prompt_Audios"),
        ("Speaking_Coach_Dark", "Recordings"),
        ("Expression_Master_Dark", "Correct_Answer"),
        ("Person_Profile_Dark", "Photo"),
    ],
)
def test_positions_without_a_button_are_not_supported(note_type, field_name):
    with pytest.raises(TTSNotSupportedError):
        source(note_type, field_name)


def test_handlers_without_ai_voice_answer_none():
    """沒有 AI 語音按鈕的卡、或不是按鈕的位置：tts_text 回 None（BaseHandler 的預設）。"""
    for handler in handler_registry.all_handlers():
        assert handler.tts_text("No_Such_Field", "none", {}) is None, handler.handler_name
        assert handler.field_language("No_Such_Field", {}) is None, handler.handler_name


def language(note_type: str, field_name: str, **values: str) -> str | None:
    note = _model_note(1, note_type, **values)
    return handler_registry.handler_for_note_type(note_type).field_language(field_name, note.fields)


@pytest.mark.parametrize(
    ("note_type", "field_name", "values", "locale"),
    [
        ("Speaking_Trilingual_Dark", "References_ZH", {}, "zh-TW"),
        ("Speaking_Trilingual_Dark", "Recordings_EN", {}, "en-US"),
        ("Speaking_Trilingual_Dark", "Prompt", {}, None),
        ("Speaking_Coach_Dark", "Recordings", {"Target_Language": "ko-KR"}, "ko-KR"),
        ("Speaking_Coach_Dark", "References", {"Prompt": "自己紹介して"}, "ja-JP"),
        ("Speaking_Coach_Dark", "Prompt_Audios", {"Prompt": "Introduce yourself"}, "en-US"),
        ("Speaking_Coach_Dark", "Recordings", {"References": json.dumps([{"content": "はじめまして"}])}, "ja-JP"),
        ("Speaking_Coach_Dark", "Recordings", {}, None),
        ("Speaking_Coach_Dark", "Context", {"Target_Language": "ja-JP"}, None),
        ("Expression_Master_Dark", "Answer_Audios", {"Reorganized_Expression": "今日は暑い"}, "ja-JP"),
        ("Expression_Master_Dark", "Correct_Answer", {"Correct_Answer": "It is hot."}, "en-US"),
        ("Expression_Micro_Dark", "Phrase_Audios", {"Target_Phrase": "お疲れ様"}, "ja-JP"),
        ("Expression_Micro_Dark", "Phrase_Audios", {}, None),
    ],
)
def test_every_handler_answers_the_language_of_its_fields(note_type, field_name, values, locale):
    """各種卡都用同一個方法 field_language 回答語言（BCP-47 標籤），錄音評分與 AI 語音共用。"""
    assert language(note_type, field_name, **values) == locale


def test_an_unknown_language_cannot_be_read_aloud():
    with pytest.raises(TTSNotSupportedError) as caught:
        source("Speaking_Coach_Dark", "Prompt_Audios", Prompt="안녕하세요", Target_Language="ko-KR")
    assert caught.value.message == "這張卡片的語言是 ko-KR，還不支援 AI 語音。"


@pytest.mark.parametrize(("text", "locale"), [("こんにちは", "ja-JP"), ("Hello", "en-US"), ("  ", None)])
def test_guess_locale(text, locale):
    assert guess_locale(text) == locale


def test_a_source_needs_text():
    with pytest.raises(ValueError):
        TTSSource("  ", "JA")


@pytest.mark.parametrize(
    ("text", "language"),
    [("こんにちは", "JA"), ("本日休業", "JA"), ("Good morning!", "EN"), ("カフェでcoffee", "JA"), ("ｶﾀｶﾅ", "JA"), ("2026", "JA")],
)
def test_expression_language_is_guessed_from_the_text(text, language):
    assert guess_language(text) == language


@pytest.mark.parametrize(("locale", "code"), [("ja-JP", "JA"), ("en_us", "EN"), ("zh-TW", "ZH"), ("ko-KR", None), ("", None)])
def test_language_of_locale(locale, code):
    assert language_of_locale(locale) == code


def test_plain_text_decodes_entities_and_keeps_line_breaks():
    assert plain_text("<div>A &amp; B</div><div>C</div>") == "A & B\nC"


# ---------------------------------------------------------------- 合成服務


@pytest.fixture
def registry():
    reg = fake_registry()
    with mock.patch.object(tts_service, "get_registry", return_value=reg):
        yield reg


@pytest.fixture
def engine(registry) -> FakeEngine:
    return registry.engine("fake")


@pytest.fixture
def mp3(monkeypatch):
    converted = []

    async def to_mp3(self, data, detected, *, purpose="upload"):
        converted.append((data, detected, purpose))
        return b"ID3mp3"

    monkeypatch.setattr(media_service.MediaService, "_to_mp3", to_mp3)
    return converted


JA = TTSSource("こんにちは", "JA")


def media(tmp_path) -> MediaService:
    return MediaService(staging=MediaStaging(tmp_path / "s"))


def test_voice_choice_puts_starred_voices_last(registry):
    choice = _run(tts_service.voice_choice(JA))
    assert [voice.full_id for voice in choice.voices] == ["fake:maki", "fake:kou"]
    assert choice.starred == ("fake:kou",)
    assert choice.default_voice == "fake:kou"


def test_several_starred_voices(monkeypatch):
    reg = fake_registry(defaults={"JA": "fake:maki,fake:kou"})
    choice = _run(tts_service.voice_choice(JA, registry=reg))
    assert [voice.full_id for voice in choice.voices] == ["fake:maki", "fake:kou"]
    assert choice.starred == ("fake:maki", "fake:kou")
    assert choice.default_voice == "fake:maki"


def test_voice_choice_for_a_language_without_voices(registry):
    with pytest.raises(TTSNotSupportedError) as caught:
        _run(tts_service.voice_choice(TTSSource("Hello", "EN")))
    assert caught.value.message == "英文還不支援 AI 語音。"


def test_a_broken_engine_is_reported_as_a_settings_error_not_as_unsupported():
    """.env 打錯（例如 BASE_URL 少了 http://）不能被說成「日文還不支援」。"""
    reg = fake_registry({"voicepeak": {"BASE_URL": "vp.test:8000"}}, voicepeak=VoicePeakEngine)
    with pytest.raises(TTSEngineError) as caught:
        _run(tts_service.voice_choice(JA, registry=reg))
    assert caught.value.error_code == "TTS_CONFIG"
    assert "BASE_URL" in caught.value.message


def test_no_engine_at_all_is_still_unsupported():
    with pytest.raises(TTSNotSupportedError):
        _run(tts_service.voice_choice(JA, registry=fake_registry({})))


def test_an_engine_turned_off_is_still_unsupported():
    with pytest.raises(TTSNotSupportedError):
        _run(tts_service.voice_choice(JA, registry=fake_registry({"fake": {"ENABLED": "false"}})))


def test_a_service_that_is_off_is_not_reported_as_unsupported():
    with pytest.raises(TTSEngineError) as caught:
        _run(tts_service.voice_choice(JA, registry=fake_registry({"down": {}})))
    assert caught.value.error_code == "TTS_UNREACHABLE"


def test_synthesize_stages_an_mp3_with_speaker_and_avatar(engine, mp3, tmp_path, avatars):
    (avatars / "弦巻マキ.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg")
    service = media(tmp_path)
    clip = _run(tts_service.synthesize(JA, "fake:maki", media=service))
    assert engine.calls == [("こんにちは", "maki", "JA")]
    assert mp3 == [(wav_bytes(), "wav", "tts")]
    assert clip.speaker == "弦巻マキ"
    assert clip.avatar == "弦巻マキ.jpg"
    assert clip.filename.startswith("web_audio_") and clip.filename.endswith(".mp3")
    assert service.staging.read(clip.filename) == b"ID3mp3"
    assert clip.size == len(b"ID3mp3")


def test_synthesize_without_an_avatar_leaves_it_blank(registry, mp3, tmp_path, avatars):
    assert _run(tts_service.synthesize(JA, "fake:kou", media=media(tmp_path))).avatar == ""


def test_synthesize_retries_and_reports_progress(engine, mp3, tmp_path):
    engine.failures = [TTSEngineError("off", kind=FailureKind.UNREACHABLE)]
    progress = []

    async def on_retry(attempt, total):
        progress.append((attempt, total))

    _run(tts_service.synthesize(JA, "fake:maki", on_retry=on_retry, media=media(tmp_path)))
    assert progress == [(2, 3)]
    assert len(engine.calls) == 2


def test_a_rejected_text_is_not_retried_and_nothing_is_staged(engine, mp3, tmp_path):
    engine.failures = [TTSEngineError("這段文字念不了：x", kind=FailureKind.REJECTED)]
    with pytest.raises(TTSEngineError) as caught:
        _run(tts_service.synthesize(JA, "fake:maki", media=media(tmp_path)))
    assert caught.value.error_code == "TTS_REJECTED"
    assert len(engine.calls) == 1
    assert mp3 == []


@pytest.mark.parametrize("voice", ["fake:nobody", "other:maki", "maki", "fake:MAKI"])
def test_unknown_voices_are_refused(registry, voice):
    with pytest.raises(TTSNotSupportedError):
        _run(tts_service.synthesize(JA, voice))


def test_a_voice_that_cannot_read_the_language_is_refused(registry):
    with pytest.raises(TTSNotSupportedError) as caught:
        _run(tts_service.synthesize(TTSSource("Hello", "EN"), "fake:maki"))
    assert caught.value.message == "弦巻マキ念不了英文，請換一個角色。"


# ---------------------------------------------------------------- 轉 mp3（真的走轉檔器，只是不呼叫 ffmpeg）


def test_synthesized_wav_goes_through_the_converter(tmp_path):
    converter = FakeConverter()
    service = MediaService(MediaStaging(tmp_path), converter_factory=lambda: converter)
    staged = _run(service.stage_as_mp3(wav_bytes(), "wav"))
    assert converter.sources[0][0] == "upload.wav"
    assert converter.sources[0][1] == wav_bytes()
    assert staged["filename"].endswith(".mp3")
    assert staged["kind"] == "audio"


def test_an_mp3_over_the_limit_is_refused(tmp_path):
    converter = FakeConverter(result=b"\xff" * (MAX_MEDIA_BYTES["audio"] + 1))
    service = MediaService(MediaStaging(tmp_path), converter_factory=lambda: converter)
    with pytest.raises(MediaTooLargeError):
        _run(service.stage_as_mp3(wav_bytes(), "wav"))


def test_without_ffmpeg_the_message_does_not_ask_to_upload_another_file(tmp_path):
    def missing():
        raise FileNotFoundError("ffmpeg")

    service = MediaService(MediaStaging(tmp_path), converter_factory=missing)
    with pytest.raises(MediaConverterUnavailableError) as caught:
        _run(service.stage_as_mp3(wav_bytes(), "wav"))
    assert "上傳" not in caught.value.message
    assert "AI 語音" in caught.value.message


def test_a_failed_conversion_asks_to_generate_again(tmp_path):
    converter = FakeConverter(error=FfmpegError("bad", return_code=1, stderr_output="bad"))
    service = MediaService(MediaStaging(tmp_path), converter_factory=lambda: converter)
    with pytest.raises(MediaConvertFailedError) as caught:
        _run(service.stage_as_mp3(wav_bytes(), "wav"))
    assert "重新生成" in caught.value.message


# ---------------------------------------------------------------- API


def tts_url(handler: str, note_id: int) -> str:
    return f"/api/v1/handlers/{handler}/notes/{note_id}/tts"


@pytest.fixture
def coach_ja(client):
    refs = json.dumps([{"content": "はじめまして", "audios": []}], ensure_ascii=False)
    client.anki.notes[5] = _coach(5, Prompt="自己紹介", References=refs, Target_Language="ja-JP")
    return 5


def test_get_choice(client, registry, coach_ja):
    response = client.get(tts_url("speaking_coach", coach_ja), params={"field_name": "References", "index": "0"})
    assert response.status_code == 200
    assert response.json() == {
        "text": "はじめまして",
        "sentences": ["はじめまして"],
        "language": "JA",
        "voices": [
            {"id": "fake:maki", "name": "弦巻マキ", "avatar": "", "starred": False, "style": None},
            {"id": "fake:kou", "name": "水奈瀬コウ", "avatar": "", "starred": True, "style": None},
        ],
        "default_voice": "fake:kou",
    }


def test_synthesize_then_save_with_add_audio(client, registry, mp3, coach_ja, avatars):
    """生成到暫存區、不碰 Anki；再用 add_audio 存進卡片，說話者是角色名。"""
    (avatars / "弦巻マキ.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg")
    response = client.post(tts_url("speaking_coach", coach_ja), json={"field_name": "References", "index": "0", "voice": "fake:maki"})
    assert response.status_code == 201
    body = response.json()
    assert body["speaker"] == "弦巻マキ"
    assert body["avatar"] == "弦巻マキ.jpg"
    assert body["filename"] not in client.anki.media
    preview = client.get(f"/api/v1/media/{body['filename']}")
    assert preview.content == b"ID3mp3"

    saved = client.post(
        f"/api/v1/handlers/speaking_coach/notes/{coach_ja}/actions/add_audio",
        json={"field_name": "References", "index": "0", "audio": body["filename"], "speaker": body["speaker"], "avatar": body["avatar"]},
    )
    assert saved.status_code == 200, saved.json()
    (reference,) = client.anki.items(coach_ja, "References")
    assert reference["audios"] == [{"audio": body["filename"], "speaker": "弦巻マキ", "avatar": "弦巻マキ.jpg"}]
    assert client.anki.media[body["filename"]] == b"ID3mp3"


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        (FailureKind.UNREACHABLE, 503),
        (FailureKind.TIMEOUT, 504),
        (FailureKind.REJECTED, 422),
        (FailureKind.UPSTREAM, 502),
        (FailureKind.CONFIG, 503),
        (FailureKind.RATE_LIMITED, 429),
    ],
)
def test_engine_failures_become_error_codes(client, engine, mp3, coach_ja, kind, status):
    engine.failures = [TTSEngineError("x", kind=kind)] * 3
    response = client.post(tts_url("speaking_coach", coach_ja), json={"field_name": "Prompt_Audios", "voice": "fake:maki"})
    assert _error(response) == (status, f"TTS_{kind.name}")


def test_a_language_without_voices_is_422(client, registry):
    client.anki.notes[6] = _trilingual(6, References_EN=json.dumps([{"content": "Hi"}]))
    response = client.get(tts_url("speaking_trilingual", 6), params={"field_name": "References_EN", "index": "0"})
    assert _error(response) == (422, "TTS_NOT_SUPPORTED")


def test_a_position_without_text_is_422(client, registry):
    client.anki.notes[7] = _coach(7, Prompt="", Target_Language="ja-JP")
    response = client.get(tts_url("speaking_coach", 7), params={"field_name": "Prompt_Audios"})
    assert _error(response) == (422, "TTS_NO_TEXT")


def test_a_note_of_another_handler_is_refused(client, registry, coach_ja):
    response = client.get(tts_url("speaking_trilingual", coach_ja), params={"field_name": "References"})
    assert _error(response) == (400, "NOTE_NOT_OWNED_BY_HANDLER")


def test_a_handler_whose_audio_cannot_be_saved_from_the_web_is_refused(client, registry):
    response = client.get(tts_url("person_profile", 3), params={"field_name": "Photo"})
    assert _error(response) == (400, "HANDLER_OPERATION_UNSUPPORTED")


def test_a_stale_reference_is_409(client, registry, coach_ja):
    response = client.post(tts_url("speaking_coach", coach_ja), json={"field_name": "References", "index": "3", "voice": "fake:maki"})
    assert _error(response) == (409, "JSON_ITEM_CHANGED")


@pytest.mark.parametrize(
    "body",
    [
        {"field_name": "Prompt_Audios", "voice": "fake:maki", "extra": 1},
        {"field_name": "Prompt_Audios", "voice": "maki"},
        {"field_name": "Prompt_Audios", "voice": "fake:"},
    ],
)
def test_malformed_bodies_are_refused(client, registry, coach_ja, body):
    assert client.post(tts_url("speaking_coach", coach_ja), json=body).status_code == 422


def test_status_lists_engines_and_voices(client):
    reg = fake_registry({"fake": {}, "broken": {"TYPE": "nothing"}})
    with mock.patch("app.api.tts.get_registry", return_value=reg):
        body = client.get("/api/v1/tts/voices").json()
    assert [(e["id"], e["available"], e["voices_error"]) for e in body["engines"]] == [("fake", True, ""), ("broken", False, "")]
    assert "沒有 nothing" in body["engines"][1]["reason"]
    assert [v["id"] for v in body["voices"]] == ["fake:maki", "fake:kou"]


def test_status_shows_which_engine_cannot_be_reached(client):
    reg = fake_registry({"fake": {}, "down": {}})
    with mock.patch("app.api.tts.get_registry", return_value=reg):
        body = client.get("/api/v1/tts/voices").json()
    down = next(e for e in body["engines"] if e["id"] == "down")
    assert down["available"] is True
    assert down["error_code"] == "TTS_UNREACHABLE"
    assert down["voices_error"] == "連不上語音服務（FAKE），可能沒開機"
    assert [v["id"] for v in body["voices"]] == ["fake:maki", "fake:kou"]


def test_the_status_endpoint_needs_the_api_key(client):
    with mock.patch.object(settings, "API_SECRET_KEY", "s3cret"):
        assert client.get("/api/v1/tts/voices").status_code == 401
