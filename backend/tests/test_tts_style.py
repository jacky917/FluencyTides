"""AI 語音的念法推薦：切句與接回、卡片情境、提示詞模板、推薦服務與帶念法的合成（tts_emotion 計畫書 P2）。

Reading-style recommendation: splitting sentences and joining them back, card context, prompt templates, the recommendation service and
styled synthesis. The engine is the real VOICEPEAK engine on a fake service; the LLM is a mock client.
"""

import asyncio
import json
import shutil
from pathlib import Path
from unittest import mock

import httpx
import pytest

from app.core.exceptions import LLMGenerationError, LLMServiceError
from app.core.template_engine import TemplateEngine
from app.infrastructure.tts.engines.voicepeak import VoicePeakEngine, VoicePeakStyle
from app.infrastructure.tts.errors import TTSEngineError, TTSNotSupportedError
from app.services import tts_service, tts_style
from app.services.task_handlers.registry import handler_registry
from app.services.task_handlers.shared.tts_source import TTSSource
from app.infrastructure.tts.sentences import join_sentences, split_sentences
from tests.test_note_service import _model_note
from tests.test_tts_voicepeak_style import CATALOG, FakeClock, JobService
from tests.tts_fakes import fake_registry

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"


def run(coro):
    return asyncio.run(coro)


def voicepeak_registry(service: JobService | None = None, clock: FakeClock | None = None):
    """A registry with the real VOICEPEAK engine (on a fake service) and the plain fake engine."""
    service = service or JobService()
    clock = clock or FakeClock()
    return fake_registry(
        engines={"voicepeak": {"BASE_URL": "http://vp.test:8000"}, "fake": {}},
        defaults={"JA": "voicepeak:maki"},
        voicepeak=VoicePeakEngine,
        engine_kwargs={
            "voicepeak": {
                "http_client": httpx.AsyncClient(transport=httpx.MockTransport(service)),
                "sleep": clock.sleep,
                "clock": clock,
            }
        },
    )


def llm_route(parsed=None, error: BaseException | None = None):
    """A stand-in for ``STYLE_ROUTE`` whose client answers ``parsed`` (or raises ``error``)."""
    client = mock.MagicMock()
    if error is not None:
        client.generate_structured_data = mock.AsyncMock(side_effect=error)
    else:
        client.generate_structured_data = mock.AsyncMock(
            return_value=mock.MagicMock(parsed_data=parsed, model_name="m1", raw_content=json.dumps(parsed))
        )
    return mock.MagicMock(client=mock.AsyncMock(return_value=client)), client


def note_source(note_type: str, field_name: str, index: str = "none", **values: str) -> TTSSource:
    note = _model_note(1, note_type, **values)
    handler = handler_registry.handler_for_note_type(note_type)
    return tts_service.source_for(handler, field_name, index, note.fields, note_type=note_type)


def refs(*texts: str) -> str:
    return json.dumps([{"content": text, "date": "2026-12-06", "status": 1, "audios": []} for text in texts], ensure_ascii=False)


# ---------------------------------------------------------------- 切句


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("もう、何やってるの！仕方ないなあ。", ["もう、何やってるの！", "仕方ないなあ。"]),
        ("本当？！嘘でしょ…", ["本当？！", "嘘でしょ…"]),
        ("「行こう。」と言った。", ["「行こう。」", "と言った。"]),
        ("ええ……そうですね。", ["ええ……そうですね。"]),
        ("一行目\n\n二行目", ["一行目", "二行目"]),
        ("おはよう", ["おはよう"]),
        ("Wait... really? It costs 3.5 dollars.", ["Wait...", "really?", "It costs 3.5 dollars."]),
        ("  \n ", []),
        ("（笑）いいね！）", ["（笑）いいね！）"]),
        ("お疲れ様でした！😵‍💫\n吹雪の中、大変でしたね。", ["お疲れ様でした！😵‍💫", "吹雪の中、大変でしたね。"]),
        ("🎉\nおめでとう！", ["🎉おめでとう！"]),
        ("……\nそうですか。", ["……そうですか。"]),
        ("👍", ["👍"]),
    ],
)
def test_split_sentences(text, expected):
    assert split_sentences(text) == expected


@pytest.mark.parametrize("text", ["そうなの？！ ほんとに。\n  次の行　だよ", "A. B? C!", "終わり。」」続き", "🎉\nえっ！😳 本当？"])
def test_split_sentences_keeps_the_text(text):
    """句子依序保留原文所有不是空白的字元。"""
    assert "".join(split_sentences(text)).replace(" ", "").replace("　", "") == "".join(text.split()).replace("　", "")


@pytest.mark.parametrize(
    ("sentences", "expected"),
    [
        (["もう、何やってるの！", "仕方ないなあ。"], "もう、何やってるの！仕方ないなあ。"),
        (["A: おはよう", "B: 元気？"], "A: おはよう\nB: 元気？"),
        (["嘘でしょ…", "本当に？"], "嘘でしょ…\n本当に？"),
        (["Hello.", "How are you?", "Fine!"], "Hello. How are you? Fine!"),
        (["Wait...", "really?"], "Wait... really?"),
        (["そうなの?", "本当に!", "Really?", "Yes."], "そうなの?本当に!Really? Yes."),
        (["（笑）いいね！）", "次。"], "（笑）いいね！）次。"),
        (["お疲れ様でした！😵‍💫", "吹雪の中。"], "お疲れ様でした！😵‍💫\n吹雪の中。"),
        ([], ""),
    ],
)
def test_join_sentences_puts_the_breaks_back(sentences, expected):
    assert join_sentences(sentences) == expected


@pytest.mark.parametrize(
    "text",
    [
        "A: おはよう\nB: 元気\nすごい！",
        "Hello. How are you? It costs 3.5 dollars.",
        "嘘でしょ…\n本当？！「行こう」\n次",
        "一行目。\n二行目。",
        "そうなの?本当に!",
    ],
)
def test_joined_sentences_split_into_the_same_sentences(text):
    """接回去的文字再切一次，得到同樣的句子：合成時不會把兩句念成一句。"""
    sentences = split_sentences(text)
    assert split_sentences(join_sentences(sentences)) == sentences


# ---------------------------------------------------------------- 卡片情境


def test_context_of_expression_master():
    context_json = json.dumps([{"text": "今日も残業？"}, {"text": "<b>うん</b>、もう疲れた"}], ensure_ascii=False)
    source = note_source(
        "Expression_Master_Dark", "Answer_Audios", Reorganized_Expression="お疲れ様。", Context=context_json, My_Original="おつかれ"
    )
    assert source.note_type == "Expression_Master_Dark"
    assert dict(source.context) == {"Context": "今日も残業？\n\nうん、もう疲れた", "My_Original": "おつかれ"}


def test_context_of_expression_master_reads_plain_text_and_drops_blanks():
    source = note_source("Expression_Master_Dark", "Answer_Audios", Reorganized_Expression="はい。", Context="ただの文字")
    assert dict(source.context) == {"Context": "ただの文字"}
    source = note_source("Expression_Master_Dark", "Answer_Audios", Reorganized_Expression="はい。", Context="[]")
    assert dict(source.context) == {}


def test_context_of_expression_micro():
    source = note_source(
        "Expression_Micro_Dark",
        "Phrase_Audios",
        Target_Phrase="なんでやねん",
        Context_Sentence="そんなわけないやろ、なんでやねん！",
        Native_Translation="怎麼可能啦",
    )
    assert dict(source.context) == {"Context_Sentence": "そんなわけないやろ、なんでやねん！", "Native_Translation": "怎麼可能啦"}


def test_context_of_speaking_coach():
    values = {"Prompt": "週末何してた？", "Context": "友達との雑談", "References": refs("映画を見たよ。"), "Target_Language": "ja-JP"}
    assert dict(note_source("Speaking_Coach_Dark", "Prompt_Audios", **values).context) == {"Context": "友達との雑談"}
    assert dict(note_source("Speaking_Coach_Dark", "References", "0", **values).context) == {
        "Prompt": "週末何してた？",
        "Context": "友達との雑談",
    }


def test_context_of_speaking_trilingual():
    source = note_source(
        "Speaking_Trilingual_Dark", "References_JA", "0", Title="週末", Prompt="朋友問你週末做了什麼", References_JA=refs("映画を見たよ。")
    )
    assert dict(source.context) == {"Title": "週末", "Prompt": "朋友問你週末做了什麼"}


# ---------------------------------------------------------------- 模板

POSITIONS = [
    ("Expression_Master_Dark", "Answer_Audios", "none", {"Reorganized_Expression": "お疲れ様。", "Context": '[{"text": "残業？"}]'}),
    ("Expression_Master_Dark", "Answer_Audios", "none", {"Reorganized_Expression": "お疲れ様。"}),
    ("Expression_Micro_Dark", "Phrase_Audios", "none", {"Target_Phrase": "なんでやねん", "Context_Hint": "吐槽"}),
    ("Speaking_Coach_Dark", "Prompt_Audios", "none", {"Prompt": "週末何してた？", "Target_Language": "ja-JP"}),
    ("Speaking_Coach_Dark", "References", "0", {"Prompt": "週末何してた？", "References": refs("映画を見たよ。"), "Target_Language": "ja-JP"}),
    ("Speaking_Trilingual_Dark", "References_JA", "0", {"Prompt": "週末", "References_JA": refs("映画を見たよ。楽しかった！")}),
]


@pytest.mark.parametrize(("note_type", "field_name", "index", "values"), POSITIONS)
@pytest.mark.parametrize("voice_id", ["maki", "kou", "frimomen"])
def test_every_position_renders(note_type, field_name, index, values, voice_id):
    """每種筆記類型 × 位置 × 角色都渲染得出來（StrictUndefined 不報錯），而且用到對的片段。"""
    registry = voicepeak_registry()
    engine = registry.engine("voicepeak")
    source = note_source(note_type, field_name, index, **values)
    voice = run(registry.find_voice(f"voicepeak:{voice_id}"))
    sentences = split_sentences(source.text)
    controls = run(engine.style_controls(voice_id))
    prompt = tts_style.build_prompt(tts_style.style_template(engine), engine, source, field_name, sentences, voice, controls)
    assert voice.name in prompt
    assert all(f"{number}. {sentence}" in prompt for number, sentence in enumerate(sentences))
    assert "終助詞" in prompt  # shared/language/JA.j2
    assert {"Expression_Master_Dark": "外語糾錯卡", "Expression_Micro_Dark": "知識點卡", "Speaking_Coach_Dark": "口說練習卡",
            "Speaking_Trilingual_Dark": "三語口說"}[note_type] in prompt
    for emotion in controls["emotions"]:
        assert f"`{emotion['id']}`（{emotion['label']}）" in prompt
    assert "\n\n\n" not in prompt


def test_speaking_coach_part_branches_on_field_name():
    registry = voicepeak_registry()
    engine = registry.engine("voicepeak")
    voice = run(registry.find_voice("voicepeak:maki"))
    controls = run(engine.style_controls("maki"))

    def render(field_name, index, values):
        source = note_source("Speaking_Coach_Dark", field_name, index, **values)
        template = tts_style.style_template(engine)
        return tts_style.build_prompt(template, engine, source, field_name, split_sentences(source.text), voice, controls)

    assert "**題目**" in render(*POSITIONS[3][1:])
    assert "**參考回答**" in render(*POSITIONS[4][1:])


@pytest.fixture
def template_copy(tmp_path, monkeypatch):
    """A copy of the real templates that a test may change; ``tts_style`` renders from it."""
    shutil.copytree(TEMPLATES / "prompts" / "tts", tmp_path / "prompts" / "tts")
    monkeypatch.setattr(tts_style, "get_template_engine", lambda: TemplateEngine(tmp_path))
    return tmp_path / "prompts" / "tts"


def render_master(engine_registry=None) -> str:
    registry = engine_registry or voicepeak_registry()
    engine = registry.engine("voicepeak")
    voice = run(registry.find_voice("voicepeak:maki"))
    source = TTSSource("お疲れ様。", "JA", note_type="Expression_Master_Dark")
    template = tts_style.style_template(engine)
    return tts_style.build_prompt(template, engine, source, "Answer_Audios", ["お疲れ様。"], voice, run(engine.style_controls("maki")))


def test_fragment_lookup_order(template_copy):
    """筆記類型與語言片段：引擎覆寫 → shared → 沒有；角色片段沒有時跳過。"""
    assert "外語糾錯卡" in render_master()
    (template_copy / "voicepeak" / "note").mkdir()
    (template_copy / "voicepeak" / "note" / "Expression_Master_Dark.j2").write_text("VOICEPEAK 專用的母卡說明", encoding="utf-8")
    (template_copy / "voicepeak" / "language").mkdir()
    (template_copy / "voicepeak" / "language" / "JA.j2").write_text("VOICEPEAK 專用的日文說明", encoding="utf-8")
    prompt = render_master()
    assert "VOICEPEAK 專用的母卡說明" in prompt and "外語糾錯卡" not in prompt
    assert "VOICEPEAK 專用的日文說明" in prompt and "終助詞" not in prompt

    shutil.rmtree(template_copy / "voicepeak" / "note")
    shutil.rmtree(template_copy / "voicepeak" / "language")
    (template_copy / "shared" / "note" / "Expression_Master_Dark.j2").unlink()
    (template_copy / "shared" / "language" / "JA.j2").unlink()
    (template_copy / "voicepeak" / "voices" / "maki.j2").unlink()
    prompt = render_master()
    assert "外語糾錯卡" not in prompt and "終助詞" not in prompt and "tsukkomi`（ツッコミ）很有特色" not in prompt
    assert "お疲れ様。" in prompt


def test_engine_without_main_template_has_no_styles(template_copy):
    engine = voicepeak_registry().engine("voicepeak")
    assert tts_style.supports_style(engine)
    (template_copy / "voicepeak" / "style.j2").unlink()
    assert not tts_style.supports_style(engine)
    assert not tts_style.supports_style(fake_registry().engine("fake"))


# ---------------------------------------------------------------- 推薦服務

MASTER = TTSSource("もう、何やってるの！仕方ないなあ。", "JA", note_type="Expression_Master_Dark", context={"Context": "財布を忘れた"})
ANSWER = {
    "reason": "對方又忘了錢包，先吐槽再無奈地原諒。",
    "style": {
        "segments": [
            {"index": 0, "emotions": {"tsukkomi": 0.63, "amayakashi": 0, "sekkyou": 0, "happy": 0, "teary": 0},
             "speed": 1.1, "pitch": 20, "pause": 1, "volume": 1},
            {"index": 1, "emotions": {"tsukkomi": 0, "amayakashi": 0.4, "sekkyou": 0, "happy": 0, "teary": 0},
             "speed": 1, "pitch": 0, "pause": 1, "volume": 1},
        ]
    },
}


def test_recommend_sends_the_prompt_and_schema():
    route, client = llm_route(ANSWER)
    with mock.patch.object(tts_style, "STYLE_ROUTE", route):
        result = run(tts_service.recommend_style(MASTER, "Answer_Audios", "voicepeak:maki", registry=voicepeak_registry()))
    kwargs = client.generate_structured_data.await_args.kwargs
    assert "0. もう、何やってるの！" in kwargs["user_prompt"] and "1. 仕方ないなあ。" in kwargs["user_prompt"]
    assert "財布を忘れた" in kwargs["user_prompt"]
    schema = kwargs["response_schema"]
    assert schema["required"] == ["reason", "style"]
    segments = schema["properties"]["style"]["properties"]["segments"]
    assert segments["minItems"] == segments["maxItems"] == 2
    assert set(segments["items"]["properties"]["emotions"]["required"]) == {"tsukkomi", "amayakashi", "sekkyou", "happy", "teary"}
    assert result.reason == "對方又忘了錢包，先吐槽再無奈地原諒。"
    assert isinstance(result.style, VoicePeakStyle)
    first, second = result.style.segments
    assert dict(first.emotions) == {"tsukkomi": 0.65} and first.speed == 1.1 and first.pitch == 20
    assert dict(second.emotions) == {"amayakashi": 0.4}


def test_recommend_tidies_a_partial_answer():
    route, _ = llm_route({"style": {"segments": [{"index": 1, "emotions": {"amayakashi": 3}}]}})
    with mock.patch.object(tts_style, "STYLE_ROUTE", route):
        result = run(tts_service.recommend_style(MASTER, "Answer_Audios", "voicepeak:maki", registry=voicepeak_registry()))
    assert result.reason == ""
    assert result.style.segment_is_default(result.style.segments[0])
    assert dict(result.style.segments[1].emotions) == {"amayakashi": 1.0}


@pytest.mark.parametrize(
    "parsed",
    [{"reason": "x"}, {"reason": "x", "style": "loud"}, {"reason": "用ツッコミ念", "style": {"segments": []}}],
)
def test_recommend_rejects_a_malformed_answer(parsed):
    route, _ = llm_route(parsed)
    with mock.patch.object(tts_style, "STYLE_ROUTE", route), pytest.raises(LLMGenerationError) as caught:
        run(tts_service.recommend_style(MASTER, "Answer_Audios", "voicepeak:maki", registry=voicepeak_registry()))
    assert "m1" in caught.value.message


def test_recommend_passes_llm_failures_through():
    error = LLMServiceError("模型逾時")
    route, _ = llm_route(error=error)
    with mock.patch.object(tts_style, "STYLE_ROUTE", route), pytest.raises(LLMServiceError) as caught:
        run(tts_service.recommend_style(MASTER, "Answer_Audios", "voicepeak:maki", registry=voicepeak_registry()))
    assert caught.value is error


def test_recommend_refuses_a_voice_without_styles():
    route, client = llm_route(ANSWER)
    with mock.patch.object(tts_style, "STYLE_ROUTE", route), pytest.raises(TTSNotSupportedError):
        run(tts_service.recommend_style(MASTER, "Answer_Audios", "fake:maki", registry=voicepeak_registry()))
    client.generate_structured_data.assert_not_awaited()


def test_style_route_is_declared():
    assert tts_style.STYLE_ROUTE.key == "tts.style"
    assert tts_style.STYLE_ROUTE.capabilities == frozenset({"llm"})


# ---------------------------------------------------------------- 角色的念法控制項


def test_style_info():
    registry = voicepeak_registry()
    maki = run(registry.find_voice("voicepeak:maki"))
    info = run(tts_service.style_info(maki, registry=registry))
    assert info["kind"] == "voicepeak"
    assert [emotion["label"] for emotion in info["controls"]["emotions"]] == ["ツッコミ", "甘やかし", "説教", "喜び", "涙声"]
    assert run(tts_service.style_info(run(registry.find_voice("fake:maki")), registry=registry)) is None


def test_style_info_is_none_when_the_controls_cannot_be_read():
    registry = voicepeak_registry()
    maki = run(registry.find_voice("voicepeak:maki"))
    engine = registry.engine("voicepeak")
    with mock.patch.object(engine, "style_controls", mock.AsyncMock(side_effect=TTSEngineError("down", engine_id="voicepeak"))):
        assert run(tts_service.style_info(maki, registry=registry)) is None


# ---------------------------------------------------------------- 帶念法的合成


class _Media:
    def __init__(self):
        self.staged = []

    async def stage_as_mp3(self, data, source_format):
        self.staged.append((data, source_format))
        return {"filename": "web_audio_x.mp3", "size": 3}


def test_synthesize_checks_a_client_style_and_runs_a_job():
    service = JobService()
    style = {"kind": "voicepeak", "segments": [{"emotions": {"tsukkomi": 0.6}}, {"emotions": {}, "speed": -20}]}
    audio = run(tts_service.synthesize(MASTER, "voicepeak:maki", style=style, registry=voicepeak_registry(service), media=_Media()))
    assert audio.speaker == "弦巻マキ"
    (body,) = service.bodies("/v1/voicepeak/jobs")
    assert body["voice"] == "maki"
    assert [block["text"] for block in body["blocks"]] == ["もう、何やってるの！", "仕方ないなあ。"]
    assert body["blocks"][0]["emotions"] == {"tsukkomi": 0.6}
    assert body["blocks"][1]["speed"] == 0.9


def test_synthesize_uses_a_recommended_style_as_is():
    service = JobService()
    registry = voicepeak_registry(service)
    route, _ = llm_route(ANSWER)
    with mock.patch.object(tts_style, "STYLE_ROUTE", route):
        recommended = run(tts_service.recommend_style(MASTER, "Answer_Audios", "voicepeak:maki", registry=registry))
    run(tts_service.synthesize(MASTER, "voicepeak:maki", style=recommended.style, registry=registry, media=_Media()))
    assert service.count("/v1/voicepeak/jobs") == 1


def test_synthesize_reports_progress():
    service = JobService(
        [{"status": "queued", "error": None, "progress": {"jobs_ahead": 1, "estimated_remaining_seconds": 40}},
         {"status": "done", "error": None, "progress": None}]
    )
    seen = []

    async def on_progress(progress):
        seen.append(progress)

    style = {"kind": "voicepeak", "segments": [{"emotions": {"happy": 0.5}}, {"emotions": {}}]}
    run(tts_service.synthesize(MASTER, "voicepeak:maki", style=style, on_progress=on_progress, registry=voicepeak_registry(service), media=_Media()))
    assert [(progress.jobs_ahead, progress.remaining_seconds) for progress in seen] == [(1, 40)]


def test_synthesize_rejects_a_stale_style():
    service = JobService()
    style = {"kind": "voicepeak", "segments": [{"emotions": {"tsukkomi": 0.6}}]}
    with pytest.raises(TTSEngineError) as caught:
        run(tts_service.synthesize(MASTER, "voicepeak:maki", style=style, registry=voicepeak_registry(service), media=_Media()))
    assert caught.value.status_code == 422
    assert service.count("/v1/voicepeak/jobs") == 0


def test_synthesize_refuses_a_style_for_a_voice_without_styles():
    registry = voicepeak_registry()
    with pytest.raises(TTSNotSupportedError):
        run(tts_service.synthesize(MASTER, "fake:maki", style={"kind": "voicepeak", "segments": []}, registry=registry, media=_Media()))
    assert registry.engine("fake").calls == []


def test_synthesize_without_style_is_unchanged():
    """不帶念法：對 VoicePeakService 的請求和以前一樣（簡單合成）、假引擎收不到任何念法參數。"""
    service = JobService()
    registry = voicepeak_registry(service)
    run(tts_service.synthesize(MASTER, "voicepeak:maki", registry=registry, media=_Media()))
    assert service.count("/v1/voicepeak/jobs") == 0
    assert service.bodies("/v1/audio/speech") == [{"input": MASTER.text, "voice": "maki", "speed": 1.0, "response_format": "wav"}]
    run(tts_service.synthesize(MASTER, "fake:maki", registry=registry, media=_Media()))
    assert registry.engine("fake").options == [{}]


def test_catalog_has_the_voices_the_templates_describe():
    """角色片段的檔名要對得上服務的角色 ID。"""
    voices = {path.stem for path in (TEMPLATES / "prompts" / "tts" / "voicepeak" / "voices").glob("*.j2")}
    assert voices == {voice["id"] for voice in CATALOG["voices"]}


# ---------------------------------------------------------------- API

from tests.test_note_actions_api import _coach, _error, avatars, client, staging  # noqa: E402, F401
from tests.test_tts_service import coach_ja, mp3, tts_url  # noqa: E402, F401


@pytest.fixture
def vp_service():
    return JobService()


@pytest.fixture
def vp_registry(vp_service):
    registry = voicepeak_registry(vp_service)
    with mock.patch.object(tts_service, "get_registry", return_value=registry):
        yield registry


@pytest.fixture
def two_sentences(client):
    refs = json.dumps([{"content": "もう、何やってるの！仕方ないなあ。", "audios": []}], ensure_ascii=False)
    client.anki.notes[8] = _coach(8, Prompt="財布忘れちゃった", Context="友達", References=refs, Target_Language="ja-JP")
    return 8


def test_api_choice_has_sentences_and_style_controls(client, vp_registry, two_sentences):
    response = client.get(tts_url("speaking_coach", two_sentences), params={"field_name": "References", "index": "0"})
    assert response.status_code == 200
    body = response.json()
    assert body["sentences"] == ["もう、何やってるの！", "仕方ないなあ。"]
    styles = {voice["id"]: voice["style"] for voice in body["voices"]}
    assert styles["fake:maki"] is None
    maki = styles["voicepeak:maki"]
    assert maki["kind"] == "voicepeak"
    assert [emotion["id"] for emotion in maki["controls"]["emotions"]] == ["tsukkomi", "amayakashi", "sekkyou", "happy", "teary"]
    assert [parameter["label"] for parameter in maki["controls"]["parameters"]] == ["話速", "ピッチ", "ポーズ", "音量"]


def test_api_recommend_style(client, vp_registry, two_sentences):
    route, llm = llm_route(ANSWER)
    with mock.patch.object(tts_style, "STYLE_ROUTE", route):
        response = client.post(
            tts_url("speaking_coach", two_sentences) + "/style",
            json={"field_name": "References", "index": "0", "voice": "voicepeak:maki"},
        )
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["reason"] == ANSWER["reason"]
    assert body["style"] == {
        "kind": "voicepeak",
        "segments": [
            # The LLM's engine values (speed 1.1, pitch 20) reach the web on the -100～+100 scale.
            # LLM 給的引擎值（語速 1.1、音高 20）以 -100～+100 的刻度交給網頁。
            {"emotions": {"tsukkomi": 0.65}, "speed": 10.0, "pitch": 6.66666667, "pause": 0.0, "volume": 0.0},
            {"emotions": {"amayakashi": 0.4}, "speed": 0.0, "pitch": 0.0, "pause": 0.0, "volume": 0.0},
        ],
    }
    prompt = llm.generate_structured_data.await_args.kwargs["user_prompt"]
    assert "財布忘れちゃった" in prompt and "**參考回答**" in prompt


def test_api_recommend_errors(client, vp_registry, two_sentences):
    url = tts_url("speaking_coach", two_sentences) + "/style"
    route, _ = llm_route({"reason": "x"})
    with mock.patch.object(tts_style, "STYLE_ROUTE", route):
        response = client.post(url, json={"field_name": "References", "index": "0", "voice": "voicepeak:maki"})
        assert _error(response) == (422, "LLM_GENERATION_FAILED")
        response = client.post(url, json={"field_name": "References", "index": "0", "voice": "fake:maki"})
        assert _error(response) == (422, "TTS_NOT_SUPPORTED")
        response = client.post(url, json={"field_name": "References", "index": "5", "voice": "voicepeak:maki"})
        assert _error(response) == (409, "JSON_ITEM_CHANGED")
    route, _ = llm_route(error=LLMServiceError("down"))
    with mock.patch.object(tts_style, "STYLE_ROUTE", route):
        response = client.post(url, json={"field_name": "References", "index": "0", "voice": "voicepeak:maki"})
    assert response.status_code >= 500 and response.json()["error_code"].startswith("LLM")


def test_api_synthesize_with_style(client, vp_registry, vp_service, mp3, two_sentences):
    style = {"kind": "voicepeak", "segments": [{"emotions": {"tsukkomi": 0.6}}, {"emotions": {}}]}
    response = client.post(
        tts_url("speaking_coach", two_sentences),
        json={"field_name": "References", "index": "0", "voice": "voicepeak:maki", "style": style},
    )
    assert response.status_code == 201, response.json()
    (job,) = vp_service.bodies("/v1/voicepeak/jobs")
    assert job["blocks"][0] == {"text": "もう、何やってるの！", "emotions": {"tsukkomi": 0.6}, "speed": 1.0}


@pytest.mark.parametrize(
    "style",
    [
        {"kind": "other", "segments": [{}, {}]},
        {"kind": "voicepeak", "segments": [{}]},
        {"kind": "voicepeak", "segments": [{"emotions": {"genki": 0.5}}, {}]},
        {"kind": "voicepeak", "segments": [{"speed": 150}, {}]},
    ],
)
def test_api_synthesize_rejects_a_bad_style(client, vp_registry, vp_service, mp3, two_sentences, style):
    response = client.post(
        tts_url("speaking_coach", two_sentences),
        json={"field_name": "References", "index": "0", "voice": "voicepeak:maki", "style": style},
    )
    assert _error(response) == (422, "TTS_REJECTED")
    assert vp_service.count("/v1/voicepeak/jobs") == 0


def test_api_synthesize_without_style_uses_simple_speech(client, vp_registry, vp_service, mp3, two_sentences):
    response = client.post(
        tts_url("speaking_coach", two_sentences), json={"field_name": "References", "index": "0", "voice": "voicepeak:maki"}
    )
    assert response.status_code == 201
    assert vp_service.count("/v1/audio/speech") == 1 and vp_service.count("/v1/voicepeak/jobs") == 0
