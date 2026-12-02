"""AI 語音的卡片層、合成服務與 API（tts_voicepeak 計畫書 P2）。

What each card position reads aloud and in which language, the synthesis service (voice choice, retry, staging,
speaker and avatar), and the two endpoints under ``/handlers/{handler}/notes/{note_id}/tts``. Engines are fakes;
Anki is the in-memory fake of the note-action tests; ffmpeg is replaced.
"""

import json
from unittest import mock

import pytest

from app.core.exceptions import AnkiFieldCorruptedError, JsonItemChangedError
from app.infrastructure.tts.base import RetryPolicy, TTSAudio, TTSEngine, TTSVoice
from app.infrastructure.tts.errors import (
    TTSEngineError,
    TTSFailureKind,
    TTSNotSupportedError,
    TTSNoTextError,
)
from app.infrastructure.tts.registry import TTSRegistry
from app.services import media_service, tts_service
from app.services.media_staging import MediaStaging
from app.services.task_handlers.registry import handler_registry
from app.services.task_handlers.shared.tts_source import TTSSource, guess_language, language_of_locale, plain_text
from tests.test_note_actions_api import ActionAnki, _coach, _error, _trilingual, avatars, client, staging  # noqa: F401
from tests.test_note_service import _model_note, _run

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 28


def fields_of(note) -> dict:
    return note.fields


def source(note_type: str, field_name: str, index: str = "none", **values: str) -> TTSSource:
    note = _model_note(1, note_type, **values)
    handler = handler_registry.handler_for_note_type(note_type)
    return tts_service.source_for(handler, field_name, index, note.fields)


# ---------------------------------------------------------------- 卡片：要念什麼


def test_expression_master_reads_the_reorganized_expression():
    assert source("Expression_Master_Dark", "Answer_Audios", Reorganized_Expression="今日は<b>暑い</b>ですね", Correct_Answer="x") == TTSSource("今日は暑いですね", "JA")


def test_expression_master_falls_back_to_the_correct_answer():
    assert source("Expression_Master_Dark", "Answer_Audios", Correct_Answer="It's hot today.").text == "It's hot today."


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


def test_coach_in_a_language_without_engines_has_no_language():
    assert source("Speaking_Coach_Dark", "Prompt_Audios", Prompt="Hola", Target_Language="es-ES").language is None


def test_a_reference_that_is_gone():
    with pytest.raises(JsonItemChangedError):
        source("Speaking_Coach_Dark", "References", "5", References=json.dumps([{"content": "a"}]))


def test_a_reference_that_is_not_an_object():
    with pytest.raises(AnkiFieldCorruptedError):
        source("Speaking_Coach_Dark", "References", "0", References=json.dumps(["just text"]))


def test_a_blank_reference():
    with pytest.raises(TTSNoTextError):
        source("Speaking_Coach_Dark", "References", "0", References=json.dumps([{"content": " "}]))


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


@pytest.mark.parametrize(
    ("text", "language"),
    [("こんにちは", "JA"), ("本日休業", "JA"), ("Good morning!", "EN"), ("カフェでcoffee", "JA"), ("2026", "JA")],
)
def test_expression_language_is_guessed_from_the_text(text, language):
    assert guess_language(text) == language


@pytest.mark.parametrize(("locale", "code"), [("ja-JP", "JA"), ("en_us", "EN"), ("zh-TW", "ZH"), ("ko-KR", None), ("", None)])
def test_language_of_locale(locale, code):
    assert language_of_locale(locale) == code


def test_plain_text_decodes_entities_and_keeps_line_breaks():
    assert plain_text("<div>A &amp; B</div><div>C</div>") == "A & B\nC"


# ---------------------------------------------------------------- 合成服務


class FakeEngine(TTSEngine):
    DEFAULT_LANGUAGES = frozenset({"JA"})
    DISPLAY_NAME = "FAKE"
    failures: list = []
    calls: list = []

    def retry_policy(self):
        return RetryPolicy(retry_on=frozenset({TTSFailureKind.UNREACHABLE}), max_retries=2, base_delay=0)

    @property
    def deadline(self):
        return 5.0

    async def list_voices(self):
        return [TTSVoice(self.engine_id, "maki", "弦巻マキ", self.languages), TTSVoice(self.engine_id, "kou", "水奈瀬コウ", self.languages)]

    async def synthesize(self, text, voice_id, language):
        self.calls.append((text, voice_id, language))
        if self.failures:
            raise self.failures.pop(0)
        return TTSAudio(WAV, "wav")


@pytest.fixture
def engine():
    FakeEngine.failures = []
    FakeEngine.calls = []
    return FakeEngine


@pytest.fixture
def registry(engine):
    reg = TTSRegistry({"fake": {}}, {"JA": "fake:kou"}, engine_types={"fake": engine})
    with mock.patch.object(tts_service, "get_registry", return_value=reg):
        yield reg


@pytest.fixture
def mp3(monkeypatch):
    converted = []

    async def to_mp3(self, data, detected):
        converted.append((data, detected))
        return b"ID3mp3"

    monkeypatch.setattr(media_service.MediaService, "_to_mp3", to_mp3)
    return converted


JA = TTSSource("こんにちは", "JA")


def test_voice_choice_puts_the_default_first(registry):
    choice = _run(tts_service.voice_choice(JA))
    assert [voice.full_id for voice in choice.voices] == ["fake:kou", "fake:maki"]
    assert choice.default_voice == "fake:kou"


@pytest.mark.parametrize(
    ("src", "message"),
    [(TTSSource("Hello", "EN"), "英文還不支援 AI 語音。"), (TTSSource("Hola", None), "這張卡片的語言還不支援 AI 語音。")],
)
def test_voice_choice_for_a_language_without_voices(registry, src, message):
    with pytest.raises(TTSNotSupportedError) as caught:
        _run(tts_service.voice_choice(src))
    assert caught.value.message == message


def test_synthesize_stages_an_mp3_with_speaker_and_avatar(registry, engine, mp3, tmp_path, avatars):
    (avatars / "弦巻マキ.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg")
    staging = MediaStaging(tmp_path / "s")
    clip = _run(tts_service.synthesize(JA, "fake:maki", media=media_service.MediaService(staging=staging)))
    assert engine.calls == [("こんにちは", "maki", "JA")]
    assert mp3 == [(WAV, "wav")]
    assert clip.speaker == "弦巻マキ"
    assert clip.avatar == "弦巻マキ.jpg"
    assert clip.filename.startswith("web_audio_") and clip.filename.endswith(".mp3")
    assert staging.read(clip.filename) == b"ID3mp3"
    assert clip.size == len(b"ID3mp3")


def test_synthesize_without_an_avatar_leaves_it_blank(registry, mp3, tmp_path, avatars):
    clip = _run(tts_service.synthesize(JA, "fake:kou", media=media_service.MediaService(staging=MediaStaging(tmp_path))))
    assert clip.avatar == ""


def test_synthesize_retries_and_reports_progress(registry, engine, mp3, tmp_path):
    engine.failures = [TTSEngineError(TTSFailureKind.UNREACHABLE, "off")]
    progress = []

    async def on_retry(attempt, total):
        progress.append((attempt, total))

    _run(tts_service.synthesize(JA, "fake:maki", on_retry=on_retry, media=media_service.MediaService(staging=MediaStaging(tmp_path))))
    assert progress == [(2, 3)]
    assert len(engine.calls) == 2


def test_a_rejected_text_is_not_retried_and_nothing_is_staged(registry, engine, mp3, tmp_path):
    engine.failures = [TTSEngineError(TTSFailureKind.REJECTED, "這段文字念不了：x")]
    staging = MediaStaging(tmp_path / "s")
    with pytest.raises(TTSEngineError) as caught:
        _run(tts_service.synthesize(JA, "fake:maki", media=media_service.MediaService(staging=staging)))
    assert caught.value.error_code == "TTS_REJECTED"
    assert len(engine.calls) == 1
    assert mp3 == []


@pytest.mark.parametrize("voice", ["fake:nobody", "other:maki", "maki"])
def test_unknown_voices_are_refused(registry, voice):
    with pytest.raises(TTSNotSupportedError):
        _run(tts_service.synthesize(JA, voice))


def test_a_voice_that_cannot_read_the_language_is_refused(registry):
    with pytest.raises(TTSNotSupportedError) as caught:
        _run(tts_service.synthesize(TTSSource("Hello", "EN"), "fake:maki"))
    assert caught.value.message == "弦巻マキ念不了英文，請換一個角色。"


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
        "language": "JA",
        "voices": [{"id": "fake:kou", "name": "水奈瀬コウ", "avatar": ""}, {"id": "fake:maki", "name": "弦巻マキ", "avatar": ""}],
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
        (TTSFailureKind.UNREACHABLE, 503),
        (TTSFailureKind.TIMEOUT, 504),
        (TTSFailureKind.REJECTED, 422),
        (TTSFailureKind.UPSTREAM, 502),
        (TTSFailureKind.CONFIG, 503),
    ],
)
def test_engine_failures_become_error_codes(client, registry, engine, mp3, coach_ja, kind, status):
    engine.failures = [TTSEngineError(kind, "x")] * 3
    response = client.post(tts_url("speaking_coach", coach_ja), json={"field_name": "Prompt_Audios", "voice": "fake:maki"})
    assert _error(response) == (status, f"TTS_{kind.name}")


def test_a_language_without_voices_is_422(client, registry):
    client.anki.notes[6] = _trilingual(6, References_EN=json.dumps([{"content": "Hi"}]))
    response = client.get(tts_url("speaking_trilingual", 6), params={"field_name": "References_EN", "index": "0"})
    assert _error(response) == (422, "TTS_NOT_SUPPORTED")


def test_a_note_of_another_handler_is_refused(client, registry, coach_ja):
    response = client.get(tts_url("speaking_trilingual", coach_ja), params={"field_name": "References"})
    assert _error(response) == (400, "NOTE_NOT_OWNED_BY_HANDLER")


def test_a_stale_reference_is_409(client, registry, coach_ja):
    response = client.post(tts_url("speaking_coach", coach_ja), json={"field_name": "References", "index": "3", "voice": "fake:maki"})
    assert _error(response) == (409, "JSON_ITEM_CHANGED")


def test_unknown_body_fields_are_refused(client, registry, coach_ja):
    response = client.post(tts_url("speaking_coach", coach_ja), json={"field_name": "Prompt_Audios", "voice": "fake:maki", "extra": 1})
    assert response.status_code == 422


def test_status_lists_engines_and_voices(client):
    reg = TTSRegistry({"fake": {}, "broken": {"TYPE": "nothing"}}, {}, engine_types={"fake": FakeEngine})
    with mock.patch("app.api.tts.get_registry", return_value=reg):
        body = client.get("/api/v1/tts/voices").json()
    assert [(e["id"], e["available"]) for e in body["engines"]] == [("fake", True), ("broken", False)]
    assert [v["id"] for v in body["voices"]] == ["fake:maki", "fake:kou"]
    assert body["voices_error"] == ""


def test_status_reports_a_service_that_is_off(client):
    class Down(FakeEngine):
        async def list_voices(self):
            raise TTSEngineError(TTSFailureKind.UNREACHABLE, "連不上語音服務（FAKE），可能沒開機")

    reg = TTSRegistry({"down": {}}, {}, engine_types={"down": Down})
    with mock.patch("app.api.tts.get_registry", return_value=reg):
        body = client.get("/api/v1/tts/voices").json()
    assert body["voices"] == []
    assert body["voices_error"] == "連不上語音服務（FAKE），可能沒開機"
