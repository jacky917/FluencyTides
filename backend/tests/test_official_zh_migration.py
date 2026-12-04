"""既有子卡翻譯換成官方繁體中文的遷移與還原測試。

Tests for migrating existing child cards to the official Traditional Chinese
text and restoring them (docs/wip/sabbat_official_zh_migration_FEAT_2026-12-04.md).
"""

import asyncio
import json
from types import SimpleNamespace

import pytest

import scripts.common.env  # noqa: F401  # 載入 .env，供 app.core.config 使用

from scripts.local_anki.common import migrate_official_zh as mig
from scripts.local_anki.common.official_zh_migration import (
    KEEP_NO_OFFICIAL,
    html_to_text,
    match_turns,
    plan_cloze,
    plan_context,
)
from scripts.local_anki.common.restore_official_zh import plan_restore


def _block(text, official=None, *, target=False, speaker="柊史"):
    return {"speaker": speaker, "text": text, "audio": "", "avatar": "none", "is_target": target,
            "official_translation": official}


def _turn(text, translation, *, target=False, speaker="柊史"):
    return {"speaker": speaker, "avatar": "none", "text": text, "translation": translation, "align": "left",
            "is_target": target, "audio": ""}


def _dialog(*turns):
    return json.dumps(list(turns), ensure_ascii=False)


BLOCKS = [
    _block("「あ」", "「甲」"),
    _block("「い」", "「乙」"),
    _block("「う\nえ」", "「丙\n丁」", target=True),
    _block("「お」", None),
    _block("「か」", "「戊」"),
]


class TestMatchTurns:
    def test_maps_a_contiguous_slice(self):
        """卡片是上下文中連續的一段。The card is a slice of the context."""
        turns = [_turn("「い」", "x"), _turn("「う え」", "y", target=True)]
        assert match_turns(turns, BLOCKS) == {0: 1, 1: 2}

    def test_keeps_matching_after_lines_missing_from_the_card(self):
        """舊卡少了幾句時，缺口之後的句子照樣對上。A gap in the old card."""
        turns = [_turn("「あ」", "x"), _turn("「う え」", "y", target=True), _turn("「か」", "z")]
        assert match_turns(turns, BLOCKS) == {0: 0, 1: 2, 2: 4}

    def test_distrusts_a_target_mapped_elsewhere(self):
        """目標句對到別的塊時一句都不對應。Target mapped to the wrong block."""
        blocks = [_block("「い」", "甲"), _block("「い」", "乙", target=True)]
        turns = [_turn("「い」", "x", target=True), _turn("「ん」", "y")]
        assert match_turns(turns, blocks) == {}

    def test_returns_empty_when_nothing_matches(self):
        """沒有任何一句相同時為空。Nothing matches."""
        assert match_turns([_turn("「ん」", "x")], BLOCKS) == {}

    def test_maps_nothing_when_the_target_does_not_match(self):
        """目標句對不上時沒有錨點，其他句子也不對應。No anchor, no mapping."""
        blocks = [_block("「え？」", "甲"), _block("「A」", "乙"), _block("「新」", "丙", target=True)]
        turns = [_turn("「え？」", "x"), _turn("「舊」", "y", target=True)]
        assert match_turns(turns, blocks) == {}

    def test_a_repeated_short_line_far_from_its_place_is_not_mapped(self):
        """重複出現的短句對到遠處時不對應。A repeated line drifting far is dropped."""
        filler = [_block(f"「{n}」", "z") for n in range(10)]
        blocks = [_block("「はい」", "遠處"), *filler, _block("「はい」", "近處"), _block("「T」", "丁", target=True)]
        turns = [_turn("「はい」", "x"), _turn("「舊」", "y"), _turn("「T」", "z", target=True)]
        assert match_turns(turns, blocks) == {2: 12}

    def test_a_unique_line_after_skipped_lines_is_still_mapped(self):
        """舊卡跳過幾句時，只出現一次的長句照樣對應。Unique lines survive a gap."""
        filler = [_block(f"「{n}」", "z") for n in range(10)]
        blocks = [_block("「長い一句」", "甲"), *filler, _block("「T」", "丁", target=True)]
        turns = [_turn("「長い一句」", "x"), _turn("「T」", "y", target=True)]
        assert match_turns(turns, blocks) == {0: 0, 1: 11}


class TestPlanContext:
    def test_replaces_official_turns_and_keeps_everything_else(self):
        """有官方中文的句子換掉、換行換空格；沒有的保留 LLM；其他鍵不動。"""
        old = _dialog(_turn("「い」", "LLM乙"), _turn("「う え」", "LLM丙", target=True),
                      _turn("「お」", "LLM戊"))
        plan = plan_context(old, BLOCKS)
        assert plan.skip_reason is None
        assert [(c.index, c.old, c.new) for c in plan.changes] == [(0, "LLM乙", "「乙」"), (1, "LLM丙", "「丙 丁」")]
        assert plan.kept == [(2, KEEP_NO_OFFICIAL)]
        new_turns = json.loads(plan.new_dialog_json)
        assert [t["translation"] for t in new_turns] == ["「乙」", "「丙 丁」", "LLM戊"]
        old_turns = json.loads(old)
        for before, after in zip(old_turns, new_turns, strict=True):
            assert {k: v for k, v in before.items() if k != "translation"} == \
                   {k: v for k, v in after.items() if k != "translation"}

    def test_leaves_unmatched_turns_alone(self):
        """日文對不上的句子不動，並記下來。Unmatched turns are reported and kept."""
        old = _dialog(_turn("「いい」", "LLM乙"), _turn("「う え」", "LLM丙", target=True))
        plan = plan_context(old, BLOCKS)
        assert plan.unmatched == [(0, "「いい」")]
        assert [t["translation"] for t in json.loads(plan.new_dialog_json)] == ["LLM乙", "「丙 丁」"]

    def test_turns_beyond_the_context_are_unmatched(self):
        """超出重建上下文的句子算對不上。Turns past the context are unmatched."""
        old = _dialog(_turn("「か」", "LLM戊", target=True), _turn("「き」", "LLM己"))
        plan = plan_context(old, [_block("「あ」", "「甲」"), _block("「か」", "「戊」", target=True)])
        assert plan.unmatched == [(1, "「き」")]
        assert len(plan.changes) == 1

    def test_already_official_means_no_change(self):
        """已經是官方中文時不產生新值。Nothing to write when already official."""
        plan = plan_context(_dialog(_turn("「い」", "「乙」"), _turn("「う え」", "「丙 丁」", target=True)), BLOCKS)
        assert plan.unchanged == 2 and plan.changes == [] and plan.new_dialog_json is None

    def test_skips_fields_that_do_not_round_trip(self):
        """序列化方式不同的欄位整張跳過，避免改到翻譯以外的內容。"""
        old = json.dumps([_turn("「い」", "LLM乙", target=True)])  # ASCII 跳脫，和建卡時不同
        assert plan_context(old, BLOCKS).skip_reason

    def test_skips_invalid_json_and_empty_context(self):
        """不是 JSON、或上下文是空的，整張跳過。Invalid JSON or empty context."""
        assert plan_context("not json", BLOCKS).skip_reason
        assert plan_context(_dialog(_turn("「い」", "x", target=True)), []).skip_reason


class TestPlanCloze:
    def test_replaces_with_the_target_official_text(self):
        """目標句有官方中文時換掉，換行換空格。Target has an official text."""
        plan = plan_cloze("LLM", "「う<u class=\"error-line\">\nえ</u>」", BLOCKS)
        assert (plan.status, plan.new) == ("change", "「丙 丁」")

    def test_skips_when_the_sentence_differs(self):
        """Full_Sentence_HTML 和目標句對不上時跳過。Mismatched sentence."""
        assert plan_cloze("LLM", "「ちがう」", BLOCKS).status == "skip"

    def test_keeps_llm_when_no_official_text(self):
        """目標塊沒有官方中文（含合併塊缺一段）時保留。No official text."""
        blocks = [_block("「お」", None, target=True)]
        plan = plan_cloze("LLM", "「お」", blocks)
        assert (plan.status, plan.reason, plan.new) == ("kept", KEEP_NO_OFFICIAL, None)

    def test_unchanged_and_missing_target(self):
        """已是官方中文、或上下文沒有目標句。Already official, or no target."""
        assert plan_cloze("「丙 丁」", "「う\nえ」", BLOCKS).status == "unchanged"
        assert plan_cloze("LLM", "「う」", [_block("「う」", "x")]).status == "skip"


def test_html_to_text_removes_tags_and_entities():
    """去掉標籤並解碼實體。Tags removed, entities decoded."""
    assert html_to_text('a<u class="x">b</u>&amp;c') == "ab&c"


class _FakeCache:
    """依前後文行數回傳不同上下文的假快取。Fake cache keyed by context size."""

    def __init__(self, by_size):
        self.by_size = by_size
        self.calls = []

    async def get(self, line_id, prev, nxt):
        self.calls.append((prev, nxt))
        return self.by_size[(prev, nxt)]


def _note(nid, model, **fields):
    return SimpleNamespace(noteId=nid, modelName=model, fields={k: {"value": v, "order": 0} for k, v in fields.items()})


class TestPlanRecord:
    MODELS = {"jp_verb_pair": ("JP_Context_Dark", "JP_VerbPair_Cloze_Dark")}

    def _run(self, record, notes, cache):
        report = mig.MigrationReport()
        asyncio.run(mig.plan_record(record, notes, cache, self.MODELS, report))
        return report

    def test_uses_the_wide_context_when_the_configured_one_misses_turns(self, monkeypatch):
        """設定的行數對不上時改用較寬的前後文。Falls back to the wide context."""
        monkeypatch.setattr(mig, "context_sizes", lambda card_type: (1, 1))
        narrow = [_block("「う\nえ」", "「丙\n丁」", target=True)]
        cache = _FakeCache({(1, 1): narrow, (mig.WIDE_CONTEXT, mig.WIDE_CONTEXT): BLOCKS})
        dialog = _dialog(_turn("「い」", "LLM乙"), _turn("「う え」", "LLM丙", target=True))
        notes = {
            10: _note(10, "JP_Context_Dark", Dialog_JSON=dialog),
            11: _note(11, "JP_VerbPair_Cloze_Dark", Translation="LLM丙", Full_Sentence_HTML="「う\nえ」"),
        }
        report = self._run(mig.LogRecord(1, 100, "jp_verb_pair", 10, 11), notes, cache)
        assert {(c.note_id, c.field, c.context_size) for c in report.changes} == {
            (10, "Dialog_JSON", "wide"), (11, "Translation", "configured")}
        assert report.counts["turns_changed"] == 2 and report.unmatched == []

    def test_skips_missing_notes_and_wrong_models(self, monkeypatch):
        """Anki 沒有的筆記與筆記類型不符的筆記不動。Missing note or wrong model."""
        monkeypatch.setattr(mig, "context_sizes", lambda card_type: (1, 1))
        notes = {11: _note(11, "Other", Translation="x", Full_Sentence_HTML="y")}
        report = self._run(mig.LogRecord(1, 100, "jp_verb_pair", 10, 11), notes, _FakeCache({}))
        assert [(n, k) for n, k, _ in report.skipped] == [(10, "context"), (11, "cloze")]
        assert report.changes == []


def test_drop_duplicate_notes_leaves_shared_notes_alone():
    """被兩筆紀錄指向的筆記不動。A note shared by two records is skipped."""
    report = mig.MigrationReport()
    records = [mig.LogRecord(1, 100, "jp_verb_pair", 10, 11), mig.LogRecord(2, 101, "jp_core_verb", 10, 12)]
    kept = mig.drop_duplicate_notes(records, report)
    assert [(r.context_note_id, r.cloze_note_id) for r in kept] == [(None, 11), (None, 12)]
    assert [n for n, _, _ in report.skipped] == [10]


def test_plan_restore_only_writes_fields_still_holding_the_new_value():
    """只還原仍是遷移寫入值的欄位；被改過的列為衝突。Restore only untouched fields."""
    changes = [
        {"note_id": 1, "field": "Translation", "old": "o1", "new": "n1"},
        {"note_id": 2, "field": "Translation", "old": "o2", "new": "n2"},
        {"note_id": 3, "field": "Dialog_JSON", "old": "o3", "new": "n3"},
        {"note_id": 4, "field": "Translation", "old": "o4", "new": "n4"},
    ]
    current = {(1, "Translation"): "n1", (2, "Translation"): "o2", (3, "Dialog_JSON"): "edited"}
    plan = plan_restore(changes, current)
    assert plan.restore == [(1, "Translation", "o1")]
    assert plan.already == 1 and plan.conflicts == [(3, "Dialog_JSON")] and plan.missing == [4]


def test_report_json_carries_old_and_new_for_restore():
    """計畫檔帶改前與改後，供還原使用。The plan file is the backup."""
    report = mig.MigrationReport()
    report.changes.append(mig.FieldChange(1, "Translation", "old", "new", 5, 100, "jp_verb_pair", "configured"))
    data = mig.report_to_json(report, game_id="G", created_at="t")
    assert data["changes"][0]["old"] == "old" and data["changes"][0]["new"] == "new"
    assert plan_restore(data["changes"], {(1, "Translation"): "new"}).restore == [(1, "Translation", "old")]


class _FakeAnki:
    """In-memory AnkiConnect stand-in for the write flow.

    寫入流程用的記憶體版 AnkiConnect。
    """

    def __init__(self, values, *, sync_fails=False, fail_on=None, edit_on_sync=None):
        self.values = dict(values)  # (note_id, field) -> value
        self.sync_fails = sync_fails
        self.fail_on = fail_on  # note id whose update fails
        self.edit_on_sync = edit_on_sync  # ((note_id, field), value) applied by the first sync
        self.syncs = 0
        self.last_sync = None

    async def sync(self, raise_errors=False, force=False):
        self.syncs += 1
        if self.edit_on_sync and self.syncs == 1:
            key, value = self.edit_on_sync
            self.values[key] = value
        self.last_sync = SimpleNamespace(ok=not self.sync_fails, error="offline" if self.sync_fails else None)
        if self.sync_fails and raise_errors:
            raise mig.AnkiConnectError("offline")

    async def get_notes_info(self, notes):
        ids = sorted({n for n, _ in self.values} & set(notes))
        return [_note(n, "M", **{f: v for (nid, f), v in self.values.items() if nid == n}) for n in ids]

    async def multi(self, actions):
        error = None
        for a in actions:
            note = a["params"]["note"]
            if note["id"] == self.fail_on:
                error = mig.AnkiConnectError("boom")
                continue
            for name, value in note["fields"].items():
                self.values[(note["id"], name)] = value
        if error:
            raise error


def _write(fake, tmp_path, updates, expected):
    return asyncio.run(mig.write_checked(fake, updates, expected, tmp_path, "t", "undo"))


class TestWriteChecked:
    UPDATES = [(1, "Translation", "n1"), (2, "Translation", "n2")]
    EXPECTED = [(1, "Translation", "o1"), (2, "Translation", "o2")]
    OLD = {(1, "Translation"): "o1", (2, "Translation"): "o2"}

    def test_writes_verifies_and_syncs(self, tmp_path):
        """一切正常時寫入、核對並同步。The happy path."""
        fake = _FakeAnki(self.OLD)
        assert _write(fake, tmp_path, self.UPDATES, self.EXPECTED) == mig.EXIT_OK
        assert fake.values == {(1, "Translation"): "n1", (2, "Translation"): "n2"} and fake.syncs == 2

    def test_writes_nothing_when_the_first_sync_fails(self, tmp_path):
        """寫入前同步失敗就一個都不寫。No write without a successful sync."""
        fake = _FakeAnki(self.OLD, sync_fails=True)
        assert _write(fake, tmp_path, self.UPDATES, self.EXPECTED) == mig.EXIT_SYNC_BEFORE_FAILED
        assert fake.values == self.OLD

    def test_writes_nothing_when_a_sync_brings_an_edit(self, tmp_path):
        """同步拉下來的修改會被比對抓到，不會被蓋掉。An edit pulled by the sync is kept."""
        fake = _FakeAnki(self.OLD, edit_on_sync=((2, "Translation"), "phone edit"))
        assert _write(fake, tmp_path, self.UPDATES, self.EXPECTED) == mig.EXIT_CHANGED_SINCE_PLAN
        assert fake.values == {(1, "Translation"): "o1", (2, "Translation"): "phone edit"}

    def test_logs_what_a_failed_batch_actually_wrote(self, tmp_path):
        """一批部分失敗時，記下實際寫入的欄位。A partly written batch is logged."""
        fake = _FakeAnki(self.OLD, fail_on=2)
        assert _write(fake, tmp_path, self.UPDATES, self.EXPECTED) == mig.EXIT_WRITE_INTERRUPTED
        lines = [json.loads(x) for x in (tmp_path / "written_t.jsonl").read_text(encoding="utf-8").splitlines()]
        assert lines == [{"fields": [[1, "Translation"]], "partial": True}]
        assert fake.syncs == 1

    def test_reports_fields_that_do_not_read_back(self, tmp_path):
        """讀回和預期不同時回報且不推送。A field that does not read back."""
        fake = _FakeAnki(self.OLD)
        original_multi = fake.multi

        async def multi_dropping_note_2(actions):
            await original_multi(actions)
            fake.values[(2, "Translation")] = "o2"

        fake.multi = multi_dropping_note_2
        assert _write(fake, tmp_path, self.UPDATES, self.EXPECTED) == mig.EXIT_VERIFY_FAILED
        assert "筆記 2" in (tmp_path / "verify_problems_t.txt").read_text(encoding="utf-8")
        assert fake.syncs == 1

    def test_warns_when_the_last_sync_fails(self, tmp_path):
        """最後的同步失敗時，寫入照樣完成但結束碼標示出來。The last sync fails."""
        fake = _FakeAnki(self.OLD)
        original_sync = fake.sync

        async def sync_failing_second(raise_errors=False, force=False):
            await original_sync(raise_errors, force)
            if fake.syncs == 2:
                fake.last_sync = SimpleNamespace(ok=False, error="offline")

        fake.sync = sync_failing_second
        assert _write(fake, tmp_path, self.UPDATES, self.EXPECTED) == mig.EXIT_SYNC_AFTER_FAILED
        assert fake.values[(1, "Translation")] == "n1"


class TestApplyManual:
    """手動指定的翻譯只補自動比對沒動的部分。Manual entries fill only what matching left."""

    def _setup(self):
        report = mig.MigrationReport()
        dialog = _dialog(_turn("「い」", "LLM乙"), _turn("「ん」", "LLM?", target=True))
        auto = _dialog(_turn("「い」", "「乙」"), _turn("「ん」", "LLM?", target=True))
        report.changes.append(mig.FieldChange(10, "Dialog_JSON", dialog, auto, 1, 100, "jp_verb_pair", "configured",
                                              [{"index": 0, "speaker": "柊史", "text": "「い」", "old": "LLM乙",
                                                "new": "「乙」"}]))
        report.unmatched.append((10, 1, "「ん」"))
        report.skipped.append((11, "cloze", "Full_Sentence_HTML 和目標句的日文對不上"))
        report.counts["cloze_skip"] = 1
        notes = {10: _note(10, "M", Dialog_JSON=dialog), 11: _note(11, "M", Translation="LLM", Full_Sentence_HTML="x")}
        records = {10: mig.LogRecord(1, 100, "jp_verb_pair", 10, 11), 11: mig.LogRecord(1, 100, "jp_verb_pair", 10, 11)}
        return report, notes, records

    def test_fills_an_unmatched_turn_and_a_skipped_cloze(self):
        """補上對不上的句子與跳過的 Cloze。Fill an unmatched turn and a skipped Cloze."""
        report, notes, records = self._setup()
        mig.apply_manual(report, notes, records, [
            {"note_id": 10, "field": "Dialog_JSON", "turn": 1, "text": "「ん」", "translation": "「嗯」"},
            {"note_id": 11, "field": "Translation", "translation": "「嗯」"},
        ])
        ctx = next(c for c in report.changes if c.note_id == 10)
        assert [t["translation"] for t in json.loads(ctx.new)] == ["「乙」", "「嗯」"]
        assert ctx.turns[-1]["manual"] is True
        cloze = next(c for c in report.changes if c.note_id == 11)
        assert (cloze.old, cloze.new, cloze.context_size) == ("LLM", "「嗯」", "manual")
        assert report.unmatched == [] and report.skipped == [] and report.counts["cloze_skip"] == 0

    def test_refuses_a_turn_whose_japanese_differs(self):
        """日文不同就整個拒絕。A different Japanese text is refused."""
        report, notes, records = self._setup()
        with pytest.raises(ValueError, match="日文"):
            mig.apply_manual(report, notes, records,
                             [{"note_id": 10, "field": "Dialog_JSON", "turn": 1, "text": "「ちがう」", "translation": "x"}])

    def test_refuses_to_override_an_automatic_change(self):
        """不可蓋掉自動換過的句子。An automatic change cannot be overridden."""
        report, notes, records = self._setup()
        with pytest.raises(ValueError, match="自動"):
            mig.apply_manual(report, notes, records,
                             [{"note_id": 10, "field": "Dialog_JSON", "turn": 0, "text": "「い」", "translation": "x"}])
