"""子卡台詞翻譯改用官方繁體中文（缺的才走 LLM）的單元測試。

Unit tests for using the official Traditional Chinese translation on verb
child cards, with the LLM only filling the gaps
(docs/wip/official_zh_translation_FEAT_2026-12-02.md).
"""

import asyncio
import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

import scripts.common.env  # noqa: F401  # 載入 .env，供 app.core.config 使用

from app.core.config import Settings
from app.core.template_engine import TemplateEngine
from app.schemas.llm.jp_core_verb import CoreVerbClozeResult
from app.schemas.llm.jp_verb_pair import VerbPairClozeResult, VerbPairContextResult
from app.services.task_handlers.shared import official_translation as ot
from app.services.task_handlers.shared.cloze_positioning import assemble_dialog_turns
from scripts.common.database.corpus_repository import CorpusLine
from scripts.fastapi_client.JP_VerbPair.pipeline_components import context_builder, official_zh

TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "app" / "templates"


def _block(text, *, official=None, target=False, speaker="将臣"):
    block = {"speaker": speaker, "text": text, "audio": "", "avatar": "none", "is_target": target}
    if official is not None:
        block["official_translation"] = official
    return block


class TestMergeTranslations:
    def test_official_text_always_wins_over_the_llm(self):
        """有官方中文的句子，LLM 給什麼都不採用。Official text beats the LLM."""
        dialogue = [_block("あ", official="甲"), _block("い"), _block("う", official="丙", target=True)]
        merged = ot.merge_translations(dialogue, [(0, "LLM甲"), (1, "LLM乙"), (2, "LLM丙")])
        assert merged == {0: "甲", 1: "LLM乙", 2: "丙"}

    def test_llm_entries_outside_the_dialogue_are_dropped(self):
        """超出範圍的索引丟掉。Out-of-range LLM ids are dropped."""
        dialogue = [_block("あ"), _block("い", target=True)]
        assert ot.merge_translations(dialogue, [(-1, "x"), (1, "乙"), (5, "y")]) == {1: "乙"}

    def test_blank_or_non_string_official_text_counts_as_missing(self):
        """空白或不是字串的官方中文視為沒有。Blank official text is missing."""
        dialogue = [_block("あ", official="   "), _block("い", official=None), {"text": "う", "official_translation": 3}]
        assert ot.official_translations(dialogue) == {}
        assert ot.prompt_flags(dialogue)["missing_ids"] == [0, 1, 2]

    def test_blocks_from_old_scripts_keep_the_llm_behaviour(self):
        """舊腳本沒帶官方中文：全部由 LLM 翻。Old payloads keep the LLM path."""
        dialogue = [_block("あ"), _block("い", target=True)]
        assert ot.prompt_flags(dialogue) == {"missing_ids": [0, 1], "has_official": False, "target_has_official": False}
        assert ot.merge_translations(dialogue, [(0, "甲"), (1, "乙")]) == {0: "甲", 1: "乙"}
        assert ot.target_translation(dialogue, "乙") == "乙"


class TestTargetTranslation:
    def test_uses_the_official_text_of_the_target_block(self):
        dialogue = [_block("あ", official="甲"), _block("い", official="乙", target=True)]
        assert ot.target_translation(dialogue, "LLM 譯文") == "乙"

    def test_falls_back_to_the_llm_when_the_target_has_none(self):
        dialogue = [_block("あ", official="甲"), _block("い", target=True)]
        assert ot.target_translation(dialogue, "LLM 譯文") == "LLM 譯文"


class TestPromptFlags:
    def test_some_official(self):
        dialogue = [_block("あ", official="甲"), _block("い", target=True), _block("う", official="丙")]
        assert ot.prompt_flags(dialogue) == {"missing_ids": [1], "has_official": True, "target_has_official": False}

    def test_target_official(self):
        dialogue = [_block("あ"), _block("い", official="乙", target=True)]
        assert ot.prompt_flags(dialogue) == {"missing_ids": [0], "has_official": True, "target_has_official": True}

    def test_non_string_official_text_is_logged(self, caplog):
        with caplog.at_level(logging.WARNING):
            flags = ot.prompt_flags([{"text": "あ", "official_translation": 3, "is_target": True}])
        assert flags["has_official"] is False
        assert "不是字串（int）" in caplog.text


class TestFormatContextLine:
    def test_shows_the_official_text_on_a_second_line(self):
        assert ot.format_context_line(3, _block("「行こう」", official="「走吧」")) == "[3] 将臣: 「行こう」\n    （官方中文：「走吧」）"

    def test_plain_line_without_official_text(self):
        assert ot.format_context_line(0, _block("「行こう」", speaker="-")) == "[0] -: 「行こう」"


class TestNormalizeKeptRange:
    def test_keeps_an_ordered_range(self, caplog):
        with caplog.at_level(logging.WARNING):
            assert ot.normalize_kept_range(2, 7) == (2, 7)
            assert ot.normalize_kept_range(4, 4) == (4, 4)
        assert caplog.text == ""

    def test_swaps_a_reversed_range(self, caplog):
        """寫反時對調兩端，不退回用翻譯的 id 推。A reversed range is swapped."""
        with caplog.at_level(logging.WARNING):
            assert ot.normalize_kept_range(7, 2) == (2, 7)
        assert "已對調兩端" in caplog.text


class TestAssembleWithKeptRange:
    def _dialogue(self):
        return [_block(f"句{i}", target=(i == 5)) for i in range(10)]

    def test_truncates_to_kept_range(self, caplog):
        with caplog.at_level(logging.WARNING):
            turns = assemble_dialog_turns(self._dialogue(), {i: f"譯{i}" for i in range(10)}, (3, 7))
        assert [t["text"] for t in turns] == ["句3", "句4", "句5", "句6", "句7"]
        assert [t["translation"] for t in turns] == ["譯3", "譯4", "譯5", "譯6", "譯7"]
        assert caplog.text == ""

    def test_widens_to_keep_the_target_and_clamps_the_upper_end(self, caplog):
        with caplog.at_level(logging.WARNING):
            turns = assemble_dialog_turns(self._dialogue(), {}, (7, 40))
        assert [t["text"] for t in turns] == ["句5", "句6", "句7", "句8", "句9"]
        assert turns[0]["translation"] == "(翻譯遺失)"
        assert "沒有包含目標句 5" in caplog.text
        assert "超出上下文 0～9" in caplog.text
        assert "5 句沒有翻譯" in caplog.text

    def test_clamps_the_lower_end(self):
        turns = assemble_dialog_turns(self._dialogue(), {i: "x" for i in range(10)}, (-3, 6))
        assert [t["text"] for t in turns] == [f"句{i}" for i in range(7)]

    def test_without_kept_range_uses_the_translation_ids(self):
        """沒給 kept_range 時沿用舊行為。Old behaviour without kept_range."""
        turns = assemble_dialog_turns(self._dialogue(), {4: "a", 6: "b"})
        assert [t["text"] for t in turns] == ["句4", "句5", "句6"]

    def test_official_text_is_not_copied_into_the_card(self):
        """Dialog_JSON 只放 translation，不帶 official_translation 鍵。"""
        dialogue = [_block("あ", official="甲", target=True)]
        turns = assemble_dialog_turns(dialogue, ot.merge_translations(dialogue, []), (0, 0))
        assert turns[0]["translation"] == "甲"
        assert "official_translation" not in turns[0]


class TestAssembleChildTranslations:
    """兩個 creator 共用的組卡邏輯。The assembly both creators share."""

    def test_official_text_wins_in_both_cards(self):
        dialogue = [_block("あ", official="甲"), _block("い"), _block("う", official="「丙\n丁」", target=True)]
        result = ot.assemble_child_translations(
            dialogue, [(0, "LLM甲"), (1, "LLM乙"), (2, "LLM丙")], (0, 2), "LLM 目標",
        )
        assert [t["translation"] for t in result.dialog_turns] == ["甲", "LLM乙", "「丙 丁」"]
        assert result.cloze_translation == "「丙 丁」"

    def test_llm_fills_the_target_without_official_text(self):
        dialogue = [_block("あ", official="甲"), _block("い", target=True)]
        result = ot.assemble_child_translations(dialogue, [(1, "乙")], (0, 1), "目標\n譯文")
        assert [t["translation"] for t in result.dialog_turns] == ["甲", "乙"]
        assert result.cloze_translation == "目標 譯文"

    def test_reversed_range_is_swapped_not_derived_from_translations(self):
        """LLM 只翻第 3 句，但範圍寫反成 (4, 1)：照對調後的 1～4 保留。"""
        dialogue = [_block(f"句{i}", official=f"譯{i}", target=(i == 2)) for i in range(6)]
        dialogue[3].pop("official_translation")
        result = ot.assemble_child_translations(dialogue, [(3, "LLM譯3")], (4, 1), "")
        assert [t["text"] for t in result.dialog_turns] == ["句1", "句2", "句3", "句4"]
        assert [t["translation"] for t in result.dialog_turns] == ["譯1", "譯2", "LLM譯3", "譯4"]

    def test_empty_cloze_translation_is_logged(self, caplog):
        dialogue = [_block("あ", target=True)]
        with caplog.at_level(logging.WARNING):
            result = ot.assemble_child_translations(dialogue, [(0, "甲")], (0, 0), "")
        assert result.cloze_translation == ""
        assert "Translation 會是空白" in caplog.text


class TestSchemaContract:
    """翻譯欄位必填、但允許空值。Translation fields are required but may be empty."""

    def test_context_requires_dialog_translations_but_accepts_empty(self):
        base = {"summary": "s", "kept_range": {"start_id": 0, "end_id": 1}}
        with pytest.raises(ValidationError):
            VerbPairContextResult.model_validate(base)
        assert VerbPairContextResult.model_validate({**base, "dialog_translations": []}).dialog_translations == []
        assert {"kept_range", "dialog_translations"} <= set(VerbPairContextResult.model_json_schema()["required"])

    def test_cloze_translation_is_required_but_may_be_empty(self):
        for model in (VerbPairClozeResult, CoreVerbClozeResult):
            assert "translation" in model.model_json_schema()["required"]


def _line(i, text, zh, speaker="将臣"):
    return CorpusLine(
        id=i, game_id="SenrenBanka", chapter="chapter 1-1", speaker=speaker, dialogue=text, text=text,
        voice_file=None, avatar_file=None, story_order=i, kind="line", text_zh_hant=zh,
    )


class TestContextBuilder:
    def _build(self, monkeypatch, tmp_path, lines, target, include):
        async def fake_get_context(session, script_id, prev, nxt):
            return lines

        monkeypatch.setattr(context_builder, "get_context", fake_get_context)
        return asyncio.run(context_builder.ContextBuilder().build(
            None, target, tmp_path, tmp_path, "SenrenBanka", 5, 5, include_official_zh=include,
        ))

    def test_attaches_official_text_when_enabled(self, monkeypatch, tmp_path):
        lines = [_line(1, "「おはよう」", "「早安」"), _line(2, "「行こう」", "  ", "芳乃")]
        blocks = self._build(monkeypatch, tmp_path, lines, 1, True)
        assert [b["official_translation"] for b in blocks] == ["「早安」", None]

    def test_merged_block_joins_official_text_only_when_every_part_has_it(self, monkeypatch, tmp_path):
        """旁白接在沒收尾的「」後面會合併；每一段都有官方中文才串接。"""
        both = [_line(1, "「それは", "「那是"), _line(2, "違う」", "不對的」", None)]
        assert self._build(monkeypatch, tmp_path, both, 1, True)[0]["official_translation"] == "「那是不對的」"
        half = [_line(1, "「それは", "「那是"), _line(2, "違う」", None, None)]
        assert self._build(monkeypatch, tmp_path, half, 1, True)[0]["official_translation"] is None

    def test_three_part_merge(self, monkeypatch, tmp_path):
        parts = [_line(1, "「それは", "「那是"), _line(2, "ちょっと", "有點", None), _line(3, "違う」", "不對」", None)]
        blocks = self._build(monkeypatch, tmp_path, parts, 1, True)
        assert len(blocks) == 1
        assert blocks[0]["official_translation"] == "「那是有點不對」"
        parts[1] = _line(2, "ちょっと", None, None)
        assert self._build(monkeypatch, tmp_path, parts, 1, True)[0]["official_translation"] is None

    def test_sabbat_lines_carry_official_text(self, monkeypatch, tmp_path):
        """魔女的夜宴的台詞也帶官方中文（2026-12-04 起兩款都開）。Sabbat lines carry it too."""
        lines = [
            CorpusLine(id=1, game_id="SabbatOfTheWitch", chapter="chapter　1-1", speaker="柊史", dialogue="「うん？」",
                       text="「うん？」", voice_file=None, avatar_file=None, story_order=1, kind="line",
                       text_zh_hant="「嗯？」"),
        ]

        async def fake_get_context(session, script_id, prev, nxt):
            return lines

        monkeypatch.setattr(context_builder, "get_context", fake_get_context)
        blocks = asyncio.run(context_builder.ContextBuilder().build(
            None, 1, tmp_path, tmp_path, "SabbatOfTheWitch", 5, 5, include_official_zh=True,
        ))
        assert blocks[0]["official_translation"] == "「嗯？」"

    def test_no_official_key_when_disabled(self, monkeypatch, tmp_path):
        blocks = self._build(monkeypatch, tmp_path, [_line(1, "「おはよう」", "「早安」")], 1, False)
        assert "official_translation" not in blocks[0]


class TestOfficialZhSettings:
    def test_settings_parse_the_game_list(self):
        settings = Settings.model_construct(JP_OFFICIAL_ZH_GAMES=" SenrenBanka, ,Riddle ")
        assert settings.official_zh_games == frozenset({"SenrenBanka", "Riddle"})
        assert Settings.model_construct(JP_OFFICIAL_ZH_GAMES="").official_zh_games == frozenset()

    def _enabled(self, monkeypatch, game_id, configured):
        async def fake_list_game_ids(session):
            return ["SabbatOfTheWitch", "SenrenBanka"]

        monkeypatch.setattr(official_zh, "list_game_ids", fake_list_game_ids)
        return asyncio.run(official_zh.official_zh_enabled(None, game_id, configured))

    def test_listed_game_is_enabled(self, monkeypatch, caplog):
        with caplog.at_level(logging.WARNING):
            assert self._enabled(monkeypatch, "SenrenBanka", frozenset({"SenrenBanka"})) is True
            assert self._enabled(monkeypatch, "SabbatOfTheWitch", frozenset({"SenrenBanka"})) is False
        assert caplog.text == ""

    def test_both_games_are_enabled_by_default(self, monkeypatch, caplog):
        """預設兩款都開（2026-12-04）。Both games are on by default."""
        default = Settings.model_construct().official_zh_games
        assert default == frozenset({"SenrenBanka", "SabbatOfTheWitch"})
        with caplog.at_level(logging.WARNING):
            assert self._enabled(monkeypatch, "SabbatOfTheWitch", default) is True
            assert self._enabled(monkeypatch, "SenrenBanka", default) is True
        assert caplog.text == ""

    def test_misspelt_game_id_is_logged(self, monkeypatch, caplog):
        with caplog.at_level(logging.WARNING):
            assert self._enabled(monkeypatch, "SenrenBanka", frozenset({"SenrenBanaka"})) is False
        assert "SenrenBanaka" in caplog.text


class TestPromptRendering:
    """三種情況的提示詞：全有、部分缺、全缺。Prompts for all, some, and no official text."""

    TEMPLATES = ("JP_VerbPair_Child.j2", "JP_CoreVerb_Child.j2")

    def _render(self, template, dialogue):
        context_text = "\n".join(ot.format_context_line(i, b) for i, b in enumerate(dialogue))
        return TemplateEngine(template_dir=TEMPLATE_DIR).render(
            f"prompts/anki/{template}",
            **ot.prompt_flags(dialogue),
            target_verb="見る",
            source_game="",
            context_text=context_text,
            target_sentence=next(b["text"] for b in dialogue if b["is_target"]),
        )

    def test_all_official(self):
        dialogue = [_block("あ", official="甲"), _block("い", official="乙", target=True)]
        for template in self.TEMPLATES:
            prompt = self._render(template, dialogue)
            assert "kept_range" in prompt
            assert "（官方中文：甲）" in prompt
            assert "請不要重新翻譯這些句子" in prompt
            assert "`dialog_translations` 請回傳空陣列" in prompt
            assert "下列編號的句子沒有官方中文" not in prompt
            assert "`translation` 請填空字串" in prompt
            assert "翻譯品質與語感要求" not in prompt

    def test_some_missing(self):
        dialogue = [_block("あ", official="甲"), _block("い", target=True), _block("う")]
        for template in self.TEMPLATES:
            prompt = self._render(template, dialogue)
            assert "請不要重新翻譯這些句子" in prompt
            assert "下列編號的句子沒有官方中文：1、2。" in prompt
            assert "請回傳空陣列" not in prompt
            assert "提供該句精準且語感自然的繁體中文翻譯" in prompt

    def test_none_official_keeps_the_llm_translation_instructions(self):
        dialogue = [_block("あ"), _block("い", target=True)]
        for template in self.TEMPLATES:
            prompt = self._render(template, dialogue)
            assert "（官方中文：" not in prompt
            assert "請不要重新翻譯這些句子" not in prompt
            assert "下列編號的句子沒有官方中文：0、1。" in prompt
            assert "翻譯品質與語感要求" in prompt
            assert "提供該句精準且語感自然的繁體中文翻譯" in prompt
