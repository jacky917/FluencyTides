"""人脈卡清單的調順序與改時間（``docs/wip/person_list_reorder_FEAT_2026-11-30.md``）。

Tests for moving an item within its card-face segment (``move_item``) and the lists' ordering declarations.
"""

import json
from unittest import mock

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
        _act(anki, 1, action="move_item", field="Interests", index=3, fingerprint=item_fingerprint(C), segment="有效",
             to=0)
        assert _values(_list(anki, 1, "Interests")) == ["c", "a", "x", "b"]
        ((_, fields),) = anki.updated
        assert "Updated_At" in fields

    def test_stale_index_is_found_by_fingerprint(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([A, B, C]))])
        _act(anki, 1, action="move_item", field="Interests", index=0, fingerprint=item_fingerprint(C), segment="有效",
             to=0)
        assert _values(_list(anki, 1, "Interests")) == ["c", "a", "b"]

    def test_sending_again_writes_nothing(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([C, A, B]))])
        _act(anki, 1, action="move_item", field="Interests", index=2, fingerprint=item_fingerprint(C), segment="有效",
             to=0)
        assert anki.updated == []

    def test_time_ordered_lists_are_rejected(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Praise=json.dumps([A, B]))])
        with pytest.raises(ActionContractError, match="讚美素材"):
            _act(anki, 1, action="move_item", field="Praise", index=0, fingerprint=item_fingerprint(A), segment="有效",
                 to=1)
        with pytest.raises(ActionContractError, match="不是人脈卡的清單"):
            _act(anki, 1, action="move_item", field="Display_Name", index=0, fingerprint="x", segment="有效", to=1)
        assert anki.updated == []

    def test_changed_item_is_not_moved(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([A, B]))])
        with pytest.raises(JsonItemChangedError):
            _act(anki, 1, action="move_item", field="Interests", index=0, fingerprint="zzzz", segment="有效", to=1)
        assert anki.updated == []

    def test_negative_position_is_rejected(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([A, B]))])
        with pytest.raises(InvalidNoteFieldsError):
            _act(anki, 1, action="move_item", field="Interests", index=0, fingerprint=item_fingerprint(A),
                 segment="有效", to=-1)

    def test_fingerprint_and_segment_are_required(self):
        """重送不多移、不跨段都靠它們（計畫書 D1）：省略時參數不合格式。"""
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([A, B]))])
        with pytest.raises(InvalidNoteFieldsError):
            _act(anki, 1, action="move_item", field="Interests", index=0, segment="有效", to=1)
        with pytest.raises(InvalidNoteFieldsError):
            _act(anki, 1, action="move_item", field="Interests", index=0, fingerprint=item_fingerprint(A), to=1)

    def test_item_moved_to_another_segment_elsewhere_is_not_moved(self):
        """網頁還在排「有效」時，C 在 TG 被劃掉了：指紋不含劃掉日，照樣對得上，但不能在「已劃掉」那一段裡排。"""
        struck = {**C, "ended": "2026-11-01"}
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([A, X, B, struck]))])
        with pytest.raises(JsonItemChangedError, match="已經不在「有效」這一段"):
            _act(anki, 1, action="move_item", field="Interests", index=3, fingerprint=item_fingerprint(C),
                 segment="有效", to=0)
        assert anki.updated == []

    def test_unknown_segment_is_a_contract_error(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([A, B]))])
        with pytest.raises(ActionContractError, match="沒有「現職」這一段"):
            _act(anki, 1, action="move_item", field="Interests", index=0, fingerprint=item_fingerprint(A),
                 segment="現職", to=1)

    def test_followups_move_within_their_type(self):
        ask1 = {"item": "q1", "type": "ask"}
        mine = {"item": "m", "type": "my_promise"}
        ask2 = {"item": "q2", "type": "ask"}
        anki = PersonAnki([person(1, Display_Name="田中さん", Followups_JSON=json.dumps([ask1, mine, ask2]))])
        _act(anki, 1, action="move_item", field="Followups_JSON", index=2, fingerprint=item_fingerprint(ask2),
             segment="下次要問", to=0)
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

    def test_registry_requires_move_item_and_segments(self):
        """分段排序的清單要有 move_item，也要覆寫 item_segments（不然網頁的排序模式靜靜地不出現）。"""
        from pydantic import BaseModel

        from app.services.task_handlers.capabilities import HandlerCapabilities, Operation
        from app.services.task_handlers.registry import HandlerRegistry
        from tests.test_handler_base import make_handler

        class Item(BaseModel):
            word: str

        spec = {"Notes_JSON": JsonFieldSpec(item=Item, title="筆記", reorder="segmented", segments=("全部",))}
        no_action = make_handler("r1", JSON_FIELDS=("Notes_JSON",), JSON_FIELD_SPECS=spec,
                                 CAPABILITIES=HandlerCapabilities(update_json=Operation(supported=True)))
        with pytest.raises(RuntimeError, match="沒有開放 move_item"):
            HandlerRegistry().register(no_action)
        caps = HandlerCapabilities(update_json=Operation(supported=True), actions=("move_item",))
        no_segments = make_handler("r2", JSON_FIELDS=("Notes_JSON",), JSON_FIELD_SPECS=spec, CAPABILITIES=caps)
        with pytest.raises(RuntimeError, match="沒有覆寫 item_segments"):
            HandlerRegistry().register(no_segments)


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
        assert [("上移", f"pp:mv:5:IN:2:{fp}:0:0"), ("下移", f"pp:mv:5:IN:2:{fp}:0:2")] in rows

    def test_no_move_up_at_the_top_or_down_at_the_bottom(self):
        rows, fp = _menu_rows("Interests", [A, X, B, C], 0)
        assert [("下移", f"pp:mv:5:IN:0:{fp}:0:1")] in rows
        rows, fp = _menu_rows("Interests", [A, X, B, C], 3)
        assert [("上移", f"pp:mv:5:IN:3:{fp}:0:1")] in rows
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
    @staticmethod
    def _services(items_after):
        from tests.test_person_profile_bot import _card_service, _note, _note_service

        return _note_service(), _card_service(_note(Interests=json.dumps(items_after)))

    def test_move_runs_the_action_and_shows_the_menu_at_the_new_place(self):
        from tests.test_bot_replies import _assert_tg_html, _fsm, _sent
        from tests.test_person_item_edit import _tap

        # 讀到的是移動後的清單：C 已經是「有效」的第 0 筆
        note_service, card_service = self._services([C, A, X, B])
        fp = item_fingerprint(C)
        query = _tap(f"pp:mv:5:IN:3:{fp}:0:0", _fsm(), note_service, card_service)
        note_service.run_action.assert_awaited_once_with(
            5, "move_item", {"field": "Interests", "index": 3, "fingerprint": fp, "segment": "有效", "to": 0}
        )
        (text,) = _sent(query.message.answer)
        _assert_tg_html(text)
        assert text.startswith("已移到「有效」的第 1 筆")
        rows = query.message.answer.await_args.kwargs["reply_markup"].inline_keyboard
        # 新位置是段頭：只有下移，按鈕帶的是新的序號 0
        assert [("下移", f"pp:mv:5:IN:0:{fp}:0:1")] in [[(b.text, b.callback_data) for b in row] for row in rows]

    def test_same_content_twice_still_finds_the_moved_one(self):
        """同內容的兩筆指紋相同：用移動後的位置找，不會回「已經變了」（其實已經移好）。"""
        from tests.test_bot_replies import _fsm, _sent
        from tests.test_person_item_edit import _tap

        note_service, card_service = self._services([B, A, dict(A)])
        query = _tap(f"pp:mv:5:IN:0:{item_fingerprint(A)}:0:1", _fsm(), note_service, card_service)
        assert _sent(query.message.answer)[0].startswith("已移到「有效」的第 2 筆")

    def test_menu_failure_after_the_move_still_says_it_moved(self):
        from app.infrastructure.anki.client import AnkiConnectError
        from tests.test_bot_replies import _fsm, _sent
        from tests.test_person_item_edit import _tap
        from tests.test_person_profile_bot import _note_service

        card_service = mock.MagicMock()
        card_service.get_note = mock.AsyncMock(side_effect=AnkiConnectError("timeout"))
        query = _tap(f"pp:mv:5:IN:3:{item_fingerprint(C)}:0:0", _fsm(), _note_service(), card_service)
        (text,) = _sent(query.message.answer)
        assert text.startswith("已移到「有效」的第 1 筆") and "重新打開清單" in text

    def test_changed_segment_offers_the_list_with_the_reason(self):
        from tests.test_bot_replies import _fsm, _sent
        from tests.test_person_item_edit import _tap

        note_service, card_service = self._services([A, B])
        note_service.run_action.side_effect = JsonItemChangedError("「有效」這一段現在只有 2 筆，移不到第 4 筆")
        query = _tap(f"pp:mv:5:IN:0:{item_fingerprint(A)}:0:3", _fsm(), note_service, card_service)
        (text,) = _sent(query.message.answer)
        assert "這一段現在只有 2 筆" in text
        rows = query.message.answer.await_args.kwargs["reply_markup"].inline_keyboard
        assert rows[0][0].callback_data == "pp:ls:5:IN"

    @pytest.mark.parametrize("data", ["pp:mv:5:PR:0:abc:0:1", "pp:mv:5:IN:0:abc:9:1"])
    def test_stale_buttons(self, data):
        """依時間排的清單、不存在的段：按鈕已失效。"""
        from tests.test_bot_replies import _fsm, _sent
        from tests.test_person_item_edit import _tap

        query = _tap(data, _fsm())
        assert "按鈕已失效" in _sent(query.message.answer)[-1]

    def test_callback_data_fits_telegram(self):
        longest = f"pp:mv:{10**13}:SN:999:{'z' * 8}:3:999"
        assert len(longest.encode()) <= 64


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
        assert "修改禮物" in _sent(query.message.answer)[0] and "所以每一步都會問" in _sent(query.message.answer)[0]


class TestTgChangeTimeRedo:
    def test_redo_after_a_rejected_save_asks_only_the_time_again(self):
        from tests.test_bot_replies import _fsm, _sent
        from tests.test_person_item_edit import _skip_to_preview, _tap
        from tests.test_person_profile_bot import _card_service, _note, _note_service

        job = {"company": "QBC", "title": "QA", "start": "2025", "added": "2026-11-08", "ended": ""}
        state, note_service = _fsm(), _note_service()
        card_service = _card_service(_note(Company=json.dumps([job])))
        _tap(f"pp:te:5:CO:0:{item_fingerprint(job)}", state, note_service, card_service)
        _skip_to_preview(state, note_service, card_service)
        note_service.run_action.side_effect = InvalidNoteFieldsError("離職早於到職")
        _tap("pp:save", state, note_service, card_service)
        query = _tap("pp:redo", state, note_service, card_service)
        assert "到職" in _sent(query.message.answer)[-1]
        assert _run_state(state)["edit"]["only"] == ["start", "end"]

    def test_broken_time_key_stays_time_only(self):
        from tests.test_bot_replies import _fsm
        from tests.test_person_item_edit import _tap
        from tests.test_person_profile_bot import _card_service, _note, _note_service

        gift = {"item": "咖啡豆", "direction": "given", "date": "2026/13/01"}
        state = _fsm()
        card_service = _card_service(_note(Gifts_JSON=json.dumps([gift])))
        _tap(f"pp:te:5:G:0:{item_fingerprint(gift)}", state, _note_service(), card_service)
        data = _run_state(state)
        assert data["edit"]["invalid"] == ["date"] and data["edit"]["only"] == ["date"]


def _run_state(state):
    from tests.test_bot_replies import _run

    return _run(state.get_data())
