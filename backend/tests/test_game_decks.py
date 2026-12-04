"""自他動詞、核心動詞牌組多一層遊戲的測試（docs/wip/game_decks_FEAT_2026-12-01.md）。

Tests for the per-game deck layer of the verb projects: deck and tag names, the master-card scripts, the cleanup and
homograph queries, and the migration planner. Nothing here touches a real Anki or database.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

import scripts.common.env  # noqa: F401

from app.core.config import Settings
from scripts.common.database.corpus_repository import DEFAULT_GAME_ID
from scripts.common.game_decks import (
    child_decks,
    game_root_deck,
    game_tag,
    game_title_from_tag,
    master_deck,
    validate_game_title,
)
from scripts.local_anki.common import migrate_to_game_decks as mig
from scripts.local_anki.common.deletion.profiles import get_profile
from scripts.local_anki.JP_CoreVerb import create_master_card as core_master

SABBAT = "サノバウィッチ"
SENREN = "千恋＊万花"


def _run(coro):
    return asyncio.run(coro)


class TestGameDeckNames:
    """牌組與標籤的命名。Deck and tag names."""

    def test_names_for_both_games(self):
        assert master_deck("日本語::自他動詞", SABBAT) == "日本語::自他動詞::サノバウィッチ::Master"
        assert game_root_deck("日本語::核心動詞", SENREN) == "日本語::核心動詞::千恋＊万花"
        assert child_decks("日本語::自他動詞", SENREN) == (
            "日本語::自他動詞::千恋＊万花::Context",
            "日本語::自他動詞::千恋＊万花::Cloze",
        )
        assert game_tag(SABBAT) == "Game::サノバウィッチ"

    def test_the_two_titles_use_the_agreed_characters(self):
        """「バ」是單一字元 U+30D0，「＊」是全形 U+FF0A。"""
        assert [f"{ord(c):04X}" for c in SABBAT] == ["30B5", "30CE", "30D0", "30A6", "30A3", "30C3", "30C1"]
        assert [f"{ord(c):04X}" for c in SENREN] == ["5343", "604B", "FF0A", "4E07", "82B1"]

    @pytest.mark.parametrize("title", [SABBAT, SENREN])
    def test_agreed_titles_are_valid(self, title):
        assert validate_game_title(title) == title

    @pytest.mark.parametrize("bad", ["", " ", "千恋*万花", "a_b", "a::b", 'a"b', "a\\b", " 千恋＊万花", "千恋 ＊万花"])
    def test_titles_with_anki_syntax_characters_are_rejected(self, bad):
        with pytest.raises(ValueError):
            validate_game_title(bad)

    def test_title_from_tag(self):
        assert game_title_from_tag("Game::千恋＊万花") == SENREN
        assert game_title_from_tag("Game::") is None
        assert game_title_from_tag("LLM::x") is None
        assert game_title_from_tag("FluencyTides::Generated") is None


class TestProfiles:
    """專案 profile 的牌組。Profile decks."""

    def test_default_roots(self):
        assert Settings.model_fields["JP_VERB_PAIR_ROOT_DECK"].default == "日本語::自他動詞"
        assert Settings.model_fields["JP_CORE_VERB_ROOT_DECK"].default == "日本語::核心動詞"

    def test_profile_game_decks(self):
        verb_pair = get_profile("jp_verb_pair")
        assert verb_pair.game_master_deck(SENREN) == f"{verb_pair.root_deck}::千恋＊万花::Master"
        assert verb_pair.game_deck(SABBAT) == f"{verb_pair.root_deck}::サノバウィッチ"
        core = get_profile("jp_core_verb")
        assert core.game_master_deck(SABBAT) == f"{core.root_deck}::サノバウィッチ::Master"


class FakeAnki:
    """記錄查詢的假 Anki。A fake Anki that records the searches it gets."""

    def __init__(self, masters=None):
        self.queries: list[str] = []
        self.masters = masters or {}
        self.created: list[dict] = []

    async def find_notes(self, query):
        self.queries.append(query)
        return list(self.masters)

    async def get_notes_info(self, notes=None, query=None):
        return [
            SimpleNamespace(noteId=nid, fields={"Word": {"value": word}})
            for nid, word in self.masters.items() if nid in (notes or [])
        ]

    async def _invoke(self, action, **params):
        assert action == "addNotes"
        self.created.extend(params["notes"])
        return [9000 + i for i, _ in enumerate(params["notes"])]


class TestCoreVerbMasterScript:
    """核心動詞母卡建立腳本：每款遊戲各綁各的 note id。"""

    def test_committed_core_verbs_json_uses_the_new_format(self):
        path = Path(core_master.__file__).with_name("core_verbs.json")
        entries = json.loads(path.read_text(encoding="utf-8"))
        assert entries
        assert all("note_id" not in e for e in entries)
        assert all(e["note_ids"].get(DEFAULT_GAME_ID) for e in entries)

    def test_legacy_note_id_belongs_to_the_default_game_only(self):
        entry = {"word": "見[み]る", "note_id": 11}
        assert core_master.bound_note_id(entry, DEFAULT_GAME_ID) == 11
        assert core_master.bound_note_id(entry, "SenrenBanka") is None

    def test_bind_converts_the_old_format_and_keeps_both_games(self):
        entry = {"word": "見[み]る", "note_id": 11}
        core_master.bind_note_id(entry, "SenrenBanka", 22)
        assert entry == {"word": "見[み]る", "note_ids": {DEFAULT_GAME_ID: 11, "SenrenBanka": 22}}

    def test_clear_only_removes_that_games_binding(self):
        entry = {"word": "見[み]る", "note_ids": {DEFAULT_GAME_ID: 11, "SenrenBanka": 22}}
        core_master.clear_note_id(entry, "SenrenBanka")
        assert entry["note_ids"] == {DEFAULT_GAME_ID: 11}

    def test_other_games_masters_are_created_not_skipped(self):
        """千戀＊萬花不能把魔女的夜宴的母卡當成自己已建好的而跳過。"""
        entries = [{"word": "見[み]る", "note_ids": {DEFAULT_GAME_ID: 11}}]
        client = FakeAnki()
        client.get_notes_info = mock.AsyncMock(return_value=[SimpleNamespace(noteId=11)])
        counters, changed = _run(core_master.process_verbs(
            client, entries, f"日本語::核心動詞::{SENREN}::Master", True, game_id="SenrenBanka", game_title=SENREN,
        ))
        assert counters["created"] == 1 and counters["fast_skipped"] == 0
        assert changed is False  # 乾跑不寫回

    def test_default_game_masters_still_fast_skip(self):
        entries = [{"word": "見[み]る", "note_ids": {DEFAULT_GAME_ID: 11}}]
        client = FakeAnki()
        client.get_notes_info = mock.AsyncMock(return_value=[SimpleNamespace(noteId=11)])
        counters, _ = _run(core_master.process_verbs(
            client, entries, f"日本語::核心動詞::{SABBAT}::Master", True, game_id=DEFAULT_GAME_ID, game_title=SABBAT,
        ))
        assert counters["fast_skipped"] == 1 and counters["created"] == 0

    def test_created_master_carries_the_game_tag(self):
        client = FakeAnki()
        _run(core_master.create_master_note(client, f"日本語::核心動詞::{SENREN}::Master", "見[み]る", SENREN))
        note = client.created[0]
        assert note["deckName"] == "日本語::核心動詞::千恋＊万花::Master"
        assert note["tags"] == ["CoreVerb", "ManualCreated", "Game::千恋＊万花"]


class TestSearchesUseRootDeckAndNoteType:
    """清除與同形詞表依「根牌組＋筆記類型」找，不依賴 Master／Context／Cloze 在第幾層。"""

    def test_homograph_table_searches_every_games_masters(self):
        from scripts.common.jp_homograph_table import load_homograph_table

        client = FakeAnki()
        profile = get_profile("jp_verb_pair")
        assert _run(load_homograph_table(client, profile)) == {}
        assert client.queries == [f'"deck:{profile.root_deck}" "note:JP_VerbPair_Master_Dark"']

    def test_cleanup_searches_the_whole_root_deck(self):
        from scripts.local_anki.common.deletion import cleanup

        client = FakeAnki()
        profile = get_profile("jp_core_verb")
        with (
            mock.patch.object(cleanup, "AnkiClient", return_value=SimpleNamespace(
                find_notes=client.find_notes, close=mock.AsyncMock())),
            mock.patch.object(cleanup, "corpus_async_session_factory", None),
            mock.patch.object(cleanup, "dispose_corpus_engine", mock.AsyncMock()),
            mock.patch.object(cleanup, "collect_required_media", mock.AsyncMock(return_value=set())),
        ):
            _run(cleanup.run_cleanup(profile, dry_run=True))
        root = profile.root_deck
        assert client.queries == [
            f'"deck:{root}" "note:JP_Context_Dark"',
            f'"deck:{root}" "note:JP_CoreVerb_Cloze_Dark"',
            f'"deck:{root}" "note:JP_CoreVerb_Master_Dark"',
        ]


def _note(note_id, model, tags, cards):
    return SimpleNamespace(noteId=note_id, modelName=model, tags=tags, cards=cards)


class TestMigrationPlan:
    """遷移的規劃（純函式）。"""

    PROFILE = get_profile("jp_verb_pair")
    ROOT = PROFILE.root_deck
    TITLES = {SABBAT, SENREN}

    def _plan(self, notes, decks, only=None):
        return mig.plan_project(
            self.PROFILE, notes, decks, known_titles=self.TITLES, master_title=SABBAT, only_note_ids=only)

    def test_children_follow_their_game_tag_and_masters_get_the_tag(self):
        notes = [
            _note(1, "JP_VerbPair_Master_Dark", ["VerbPair"], [11]),
            _note(2, "JP_Context_Dark", ["Game::サノバウィッチ", "LLM::x"], [22]),
            _note(3, "JP_VerbPair_Cloze_Dark", ["Game::千恋＊万花"], [33]),
        ]
        decks = {11: f"{self.ROOT}::Master", 22: f"{self.ROOT}::Context", 33: f"{self.ROOT}::Cloze"}
        plan = self._plan(notes, decks)
        assert {(m.card_id, m.to_deck) for m in plan.moves} == {
            (11, f"{self.ROOT}::サノバウィッチ::Master"),
            (22, f"{self.ROOT}::サノバウィッチ::Context"),
            (33, f"{self.ROOT}::千恋＊万花::Cloze"),
        }
        assert plan.tag_additions == [(1, "Game::サノバウィッチ")]
        assert plan.unresolved == []

    def test_cards_already_in_place_are_counted_not_moved(self):
        notes = [_note(2, "JP_Context_Dark", ["Game::サノバウィッチ"], [22])]
        plan = self._plan(notes, {22: f"{self.ROOT}::サノバウィッチ::Context"})
        assert plan.moves == [] and plan.already_in_place == 1

    def test_unresolvable_notes_are_left_alone(self):
        notes = [
            _note(2, "JP_Context_Dark", [], [22]),                       # 沒有遊戲標籤
            _note(3, "JP_Context_Dark", ["Game::未知"], [33]),            # 不在 game_profiles
            _note(4, "JP_Context_Dark", ["Game::サノバウィッチ", "Game::千恋＊万花"], [44]),  # 兩個遊戲標籤
            _note(5, "Expression_Micro_Dark", [], [55]),                  # 不是這個專案的筆記類型
            _note(6, "JP_Context_Dark", ["Game::サノバウィッチ"], [66]),  # 查不到牌組
        ]
        plan = self._plan(notes, {22: "x", 33: "x", 44: "x", 55: "x"})
        assert plan.moves == []
        assert sorted(n for n, _ in plan.unresolved) == [2, 3, 4, 5, 6]

    def test_only_note_ids_limits_the_plan(self):
        notes = [
            _note(2, "JP_Context_Dark", ["Game::サノバウィッチ"], [22]),
            _note(3, "JP_Context_Dark", ["Game::サノバウィッチ"], [33]),
        ]
        plan = self._plan(notes, {22: f"{self.ROOT}::Context", 33: f"{self.ROOT}::Context"}, only={3})
        assert [m.card_id for m in plan.moves] == [33]

    def test_plan_json_is_a_rollback_file(self):
        notes = [_note(2, "JP_Context_Dark", ["Game::サノバウィッチ"], [22])]
        plan = self._plan(notes, {22: f"{self.ROOT}::Context"})
        data = mig.plan_to_json(plan, created_at="t")
        assert data["rollback"] == {"22": f"{self.ROOT}::Context"}
        assert mig._moves_from_json(data) == plan.moves
        assert "→" in "\n".join(mig.summarize(plan))

