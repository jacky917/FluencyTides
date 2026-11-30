"""人脈卡清單的調順序與改時間（``docs/wip/person_list_reorder_FEAT_2026-11-30.md``）。

Tests for moving an item within its card-face segment (``move_item``) and the lists' ordering declarations.
"""

import json

import pytest

from app.core.exceptions import ActionContractError, InvalidNoteFieldsError, JsonItemChangedError
from app.schemas.person_profile import (
    ITEM_EDIT_KEYS,
    ITEM_TIME_KEYS,
    LIST_SEGMENTS,
    PERSON_HISTORY_FIELDS,
    PERSON_JSON_ITEMS,
    TIME_ORDERED_LISTS,
    item_fingerprint,
    item_segment,
)
from app.services.note_service import json_field_specs, json_field_state
from app.services.task_handlers.capabilities import JsonFieldSpec
from app.services.task_handlers.person_profile_handler import PersonProfileHandler, move_item
from tests.test_person_profile_handler import PersonAnki, _act, _list, person

A, B, C = {"value": "a"}, {"value": "b"}, {"value": "c"}
X = {"value": "x", "ended": "2026-01-01"}


def _values(items: list) -> list[str]:
    return [item.get("value") for item in items]


class TestSegments:
    def test_history_fields_split_into_valid_and_struck_out(self):
        assert item_segment("Interests", A) == "有效"
        assert item_segment("Interests", X) == "已劃掉"
        assert item_segment("Company", {"company": "A 社"}) == "現職"
        # 有離職年月就是以前的工作（和卡面的 isActiveEntry 相同）
        assert item_segment("Company", {"company": "A 社", "end": "2024-03"}) == "以前"

    def test_followups_split_by_type_and_status(self):
        assert item_segment("Followups_JSON", {"item": "x"}) == "下次要問"
        assert item_segment("Followups_JSON", {"item": "x", "type": "my_promise"}) == "我答應的"
        assert item_segment("Followups_JSON", {"item": "x", "type": "their_promise", "status": "done"}) == "已完成"
        # 不認得的種類卡面不顯示，不屬於任何一段
        assert item_segment("Followups_JSON", {"item": "x", "type": "other"}) is None

    def test_malformed_items_belong_to_no_segment(self):
        assert item_segment("Interests", "舊資料") is None
        assert item_segment("Interests", {"value": "  "}) is None
        assert item_segment("Family_JSON", "x") is None
        assert item_segment("Family_JSON", {"name": "Ken"}) == "全部"

    def test_every_list_is_either_time_ordered_or_segmented(self):
        lists = set(PERSON_HISTORY_FIELDS) | set(PERSON_JSON_ITEMS)
        assert set(LIST_SEGMENTS) | TIME_ORDERED_LISTS == lists
        assert set(LIST_SEGMENTS).isdisjoint(TIME_ORDERED_LISTS)

    def test_time_keys_are_edit_keys_in_order(self):
        for name, keys in ITEM_TIME_KEYS.items():
            assert [k for k in ITEM_EDIT_KEYS[name] if k in keys] == list(keys)
        assert ITEM_TIME_KEYS["Company"] == ("start", "end")
        assert "Family_JSON" not in ITEM_TIME_KEYS


class TestMoveItemFunction:
    def test_move_up_several_places(self):
        assert _values(move_item("Interests", [A, B, C], 2, 0)) == ["c", "a", "b"]

    def test_move_down_several_places(self):
        assert _values(move_item("Interests", [A, B, C], 0, 2)) == ["b", "c", "a"]

    def test_items_of_other_segments_keep_their_place(self):
        """劃掉的夾在中間時照樣留在原處，只有這一段的順序變了。"""
        assert _values(move_item("Interests", [A, X, B, C], 3, 0)) == ["c", "a", "x", "b"]
        assert _values(move_item("Interests", [A, X, B, C], 0, 1)) == ["x", "b", "a", "c"]

    def test_already_there_is_nothing_to_write(self):
        """重送時那一筆已經在 to：不寫入（用「移幾格」會再移一次）。"""
        assert move_item("Interests", [A, X, B], 2, 1) is None

    def test_does_not_change_the_given_list(self):
        items = [A, B, C]
        move_item("Interests", items, 2, 0)
        assert items == [A, B, C]

    def test_position_outside_the_segment_is_rejected(self):
        with pytest.raises(JsonItemChangedError, match="只有 2 筆"):
            move_item("Interests", [A, X, B], 0, 2)

    def test_malformed_item_cannot_move(self):
        with pytest.raises(InvalidNoteFieldsError):
            move_item("Interests", ["舊資料", A], 0, 0)

    def test_struck_out_items_move_among_themselves(self):
        y = {"value": "y", "ended": "2026-02-01"}
        assert _values(move_item("Interests", [X, A, y], 2, 0)) == ["y", "x", "a"]


class TestMoveItemAction:
    def test_moves_and_writes_once(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([A, X, B, C]))])
        _act(anki, 1, action="move_item", field="Interests", index=3, fingerprint=item_fingerprint(C), to=0)
        assert _values(_list(anki, 1, "Interests")) == ["c", "a", "x", "b"]
        ((_, fields),) = anki.updated
        assert "Updated_At" in fields

    def test_stale_index_is_found_by_fingerprint(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([A, B, C]))])
        _act(anki, 1, action="move_item", field="Interests", index=0, fingerprint=item_fingerprint(C), to=0)
        assert _values(_list(anki, 1, "Interests")) == ["c", "a", "b"]

    def test_sending_again_writes_nothing(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([C, A, B]))])
        _act(anki, 1, action="move_item", field="Interests", index=2, fingerprint=item_fingerprint(C), to=0)
        assert anki.updated == []

    def test_time_ordered_lists_are_rejected(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Praise=json.dumps([A, B]))])
        with pytest.raises(ActionContractError, match="讚美素材"):
            _act(anki, 1, action="move_item", field="Praise", index=0, fingerprint=item_fingerprint(A), to=1)
        with pytest.raises(ActionContractError):
            _act(anki, 1, action="move_item", field="Display_Name", index=0, to=1)
        assert anki.updated == []

    def test_changed_item_is_not_moved(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([A, B]))])
        with pytest.raises(JsonItemChangedError):
            _act(anki, 1, action="move_item", field="Interests", index=0, fingerprint="zzzz", to=1)
        assert anki.updated == []

    def test_negative_position_is_rejected(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([A, B]))])
        with pytest.raises(InvalidNoteFieldsError):
            _act(anki, 1, action="move_item", field="Interests", index=0, to=-1)

    def test_followups_move_within_their_type(self):
        ask1 = {"item": "q1", "type": "ask"}
        mine = {"item": "m", "type": "my_promise"}
        ask2 = {"item": "q2", "type": "ask"}
        anki = PersonAnki([person(1, Display_Name="田中さん", Followups_JSON=json.dumps([ask1, mine, ask2]))])
        _act(anki, 1, action="move_item", field="Followups_JSON", index=2, fingerprint=item_fingerprint(ask2), to=0)
        assert [f["item"] for f in _list(anki, 1, "Followups_JSON")] == ["q2", "q1", "m"]


class TestDeclarations:
    def test_specs_carry_the_ordering(self):
        specs = PersonProfileHandler.JSON_FIELD_SPECS
        assert specs["Interests"].reorder == "segmented" and specs["Interests"].segments == ("有效", "已劃掉")
        assert specs["Company"].segments == ("現職", "以前")
        assert specs["Praise"].reorder == "fixed" and specs["Praise"].segments == ()
        assert specs["Goals_JSON"].reorder == "fixed" and specs["Goals_JSON"].time_keys == ("target",)
        assert specs["Family_JSON"].time_keys == ()

    def test_handler_info_lists_the_ordering(self):
        specs = json_field_specs(PersonProfileHandler())
        assert {key: specs["Company"][key] for key in ("reorder", "segments", "time_keys")} == {
            "reorder": "segmented", "segments": ["現職", "以前"], "time_keys": ["start", "end"],
        }
        assert specs["Interactions_JSON"]["reorder"] == "fixed"

    def test_note_detail_carries_each_items_segment(self):
        raw = json.dumps([A, X, "舊資料"])
        assert json_field_state(raw, PersonProfileHandler(), "Interests")["segments"] == ["有效", "已劃掉", None]
        assert json_field_state(raw, PersonProfileHandler(), "Praise")["segments"] is None
        assert json_field_state("[{", PersonProfileHandler(), "Interests")["segments"] is None
        assert json_field_state(raw)["segments"] is None

    def test_spec_checks_its_own_shape(self):
        from pydantic import BaseModel

        class Item(BaseModel):
            when: str = ""

        with pytest.raises(ValueError, match="segments"):
            JsonFieldSpec(item=Item, title="x", reorder="segmented")
        with pytest.raises(ValueError, match="segments"):
            JsonFieldSpec(item=Item, title="x", segments=("a",))
        with pytest.raises(ValueError, match="time_keys"):
            JsonFieldSpec(item=Item, title="x", time_keys=("date",))
        assert JsonFieldSpec(item=Item, title="x", time_keys=("when",)).reorder == "manual"


# =============================================================================
# TG：長按選單的改時間、上移、下移（計畫書 P2）
# =============================================================================


def _menu_rows(field: str, items: list, index: int):
    from tests.test_person_career import _start
    from tests.test_person_profile_bot import _note

    fp = item_fingerprint(items[index])
    message, _ = _start(f"pitm-{field}-{index}_{fp}-PP_1", _note(**{field: json.dumps(items)}))
    rows = message.answer.await_args.kwargs["reply_markup"].inline_keyboard
    return [[(b.text, b.callback_data) for b in row] for row in rows], fp


def _labels(rows) -> list[str]:
    return [text for row in rows for text, _ in row]


class TestTgMenu:
    def test_move_buttons_within_the_segment(self):
        rows, fp = _menu_rows("Interests", [A, X, B, C], 2)
        assert [("上移", f"pp:mv:5:IN:2:{fp}:0"), ("下移", f"pp:mv:5:IN:2:{fp}:2")] in rows

    def test_no_move_up_at_the_top_or_down_at_the_bottom(self):
        rows, fp = _menu_rows("Interests", [A, X, B, C], 0)
        assert [("下移", f"pp:mv:5:IN:0:{fp}:1")] in rows
        rows, fp = _menu_rows("Interests", [A, X, B, C], 3)
        assert [("上移", f"pp:mv:5:IN:3:{fp}:1")] in rows
        # 劃掉的那一段只有一筆：都不顯示
        rows, _ = _menu_rows("Interests", [A, X, B, C], 1)
        assert "上移" not in _labels(rows) and "下移" not in _labels(rows)

    def test_time_ordered_lists_have_no_move_buttons(self):
        rows, _ = _menu_rows("Praise", [A, B], 0)
        assert "上移" not in _labels(rows) and "下移" not in _labels(rows)
        assert "改時間" in _labels(rows)  # 讚美素材有「時間」（when）

    def test_change_time_only_for_lists_with_a_time(self):
        rows, fp = _menu_rows("Interests", [A], 0)
        assert ("改時間", f"pp:te:5:IN:0:{fp}") in [b for row in rows for b in row]
        rows, _ = _menu_rows("Family_JSON", [{"relation": "兒子", "name": "小明"}], 0)
        assert "改時間" not in _labels(rows)


class TestTgMove:
    def test_move_runs_the_action_and_shows_the_menu_again(self):
        from tests.test_bot_replies import _assert_tg_html, _fsm, _sent
        from tests.test_person_item_edit import _tap
        from tests.test_person_profile_bot import _card_service, _note, _note_service

        note_service, card_service = _note_service(), _card_service(_note(Interests=json.dumps([A, X, B, C])))
        fp = item_fingerprint(C)
        query = _tap(f"pp:mv:5:IN:3:{fp}:1", _fsm(), note_service, card_service)
        note_service.run_action.assert_awaited_once_with(
            5, "move_item", {"field": "Interests", "index": 3, "fingerprint": fp, "to": 1}
        )
        (text,) = _sent(query.message.answer)
        _assert_tg_html(text)
        assert text.startswith("已移到這一段的第 2 筆")

    def test_time_ordered_list_button_is_stale(self):
        from tests.test_bot_replies import _fsm, _sent
        from tests.test_person_item_edit import _tap

        query = _tap("pp:mv:5:PR:0:abc:1", _fsm())
        assert "按鈕已失效" in _sent(query.message.answer)[0]


class TestTgChangeTime:
    def test_asks_only_the_time_steps_and_keeps_the_rest(self):
        from tests.test_bot_replies import _fsm, _sent
        from tests.test_person_item_edit import _skip_to_preview, _tap, _type
        from tests.test_person_profile_bot import _card_service, _note, _note_service

        job = {"company": "QBC", "title": "QA", "start": "2025", "note": "遠端", "added": "2026-11-08", "ended": ""}
        state, note_service = _fsm(), _note_service()
        card_service = _card_service(_note(Company=json.dumps([job])))
        fp = item_fingerprint(job)
        query = _tap(f"pp:te:5:CO:0:{fp}", state, note_service, card_service)
        sent = _sent(query.message.answer)
        assert "改工作經歷的時間" in sent[0] and "到職" in sent[1]
        _type(state, "2024-04")
        _skip_to_preview(state, note_service, card_service)
        _tap("pp:save", state, note_service, card_service)
        args = note_service.run_action.await_args.args
        assert args[1] == "edit_item" and args[2]["values"] == {
            "company": "QBC", "title": "QA", "start": "2024-04", "end": "", "note": "遠端",
        }

    def test_broken_key_outside_the_time_asks_everything(self):
        """時間以外的鍵格式不對：只問時間的話儲存永遠過不了，改成整筆修改。"""
        from tests.test_bot_replies import _fsm, _sent
        from tests.test_person_item_edit import _tap
        from tests.test_person_profile_bot import _card_service, _note, _note_service

        gift = {"item": "咖啡豆", "direction": "lent", "date": "2026-11-05"}
        state = _fsm()
        card_service = _card_service(_note(Gifts_JSON=json.dumps([gift])))
        query = _tap(f"pp:te:5:G:0:{item_fingerprint(gift)}", state, _note_service(), card_service)
        data = _run_state(state)
        assert data["edit"]["invalid"] == ["direction"] and data["edit"]["only"] == []
        assert "修改禮物" in _sent(query.message.answer)[0]


def _run_state(state):
    from tests.test_bot_replies import _run

    return _run(state.get_data())
