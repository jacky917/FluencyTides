"""人脈卡 handler 的測試（計畫書 docs/archive/person_profile_card_FEAT_2026-10-23.md §3.11、
docs/wip/person_field_history_FEAT_2026-11-07.md）。

Tests for the person profile handler.
"""

import asyncio
import json
import re

import pytest
from pydantic import ValidationError

from app.core.clock import today_iso
from app.core.exceptions import (
    FieldNotEditableError,
    InvalidNoteFieldsError,
    JsonItemChangedError,
    MediaFieldInvalidError,
)
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.schemas.anki import AnkiNoteInfo
from app.schemas.person_profile import PERSON_HISTORY_FIELDS, PERSON_NOTE_TYPE, RETIRED_FIELDS, PersonCreateParams, item_fingerprint
from app.services.task_handlers.person_profile_handler import PersonProfileHandler, new_card_id
from app.services.task_handlers.registry import handler_registry
from tests.test_handler_base import FakeAnki, _card_service, _relations

PERSON_FIELDS = json.load(open("app/anki_models/Person_Profile_Dark.json", encoding="utf-8"))["inOrderFields"]
JSON_FIELDS = [
    "Interactions_JSON", "Followups_JSON", "Family_JSON", "Gifts_JSON", "Key_Dates_JSON", "Contacts_JSON", "Goals_JSON",
]
HISTORY_FIELDS = list(PERSON_HISTORY_FIELDS)


def _run(coro):
    return asyncio.run(coro)


def person(note_id: int, **values: str) -> AnkiNoteInfo:
    """一筆人脈卡筆記，沒給的欄位為空。A person note with empty defaults."""
    return AnkiNoteInfo(
        noteId=note_id,
        modelName=PERSON_NOTE_TYPE,
        tags=["PersonProfile"],
        fields={name: {"value": values.get(name, ""), "order": i} for i, name in enumerate(PERSON_FIELDS)},
        cards=[note_id + 1],
    )


class PersonAnki(FakeAnki):
    """記憶體裡的 AnkiConnect，認得人脈卡，寫入會套用到筆記上（之後讀得到）。"""

    def __init__(self, notes=()) -> None:
        super().__init__(notes)
        self.models[PERSON_NOTE_TYPE] = PERSON_FIELDS

    async def update_note_fields(self, note_id: int, fields: dict[str, str]) -> None:
        await super().update_note_fields(note_id, fields)
        note = self.notes[note_id]
        for name, value in fields.items():
            note.fields[name]["value"] = value

    def value(self, note_id: int, name: str) -> str:
        return self.notes[note_id].fields[name]["value"]


def _create(anki: PersonAnki, **params) -> dict[str, str]:
    """經 CREATE_PARAMS 驗證後建立，回傳寫入的欄位。"""
    parameters = PersonCreateParams.model_validate(params).model_dump()
    parameters["tg_bot"] = "FluencyTidesBot"
    creator = handler_registry.get_creator("person_profile")
    _run(creator.execute_create(_card_service(anki), _relations(), "人脈", PERSON_NOTE_TYPE, parameters))
    (note,) = anki.added
    return note.fields


class TestDeclarations:
    def test_registered_with_capabilities(self):
        handler = handler_registry.get_handler("person_profile")
        caps = handler.CAPABILITIES.to_dict()
        assert caps["update_fields"]["supported"] and caps["delete"]["supported"]
        assert handler_registry.handler_for_note_type(PERSON_NOTE_TYPE) is handler
        # 建卡與 AI 整理在 creator（handler 拆分計畫書 D2）
        create = handler_registry.get_creator("person_profile").CAPABILITIES.to_dict()
        assert create["create"]["supported"] and create["create"]["channels"] == ["web", "tg"]
        assert create["create"]["note_type"] == PERSON_NOTE_TYPE
        assert create["fill"]["supported"] is True

    def test_json_fields_are_locked_and_photo_is_an_image(self):
        handler = PersonProfileHandler()
        assert list(handler.JSON_FIELDS) == JSON_FIELDS + HISTORY_FIELDS
        assert handler.MEDIA_FIELDS == {"Photo": "image"}

    def test_history_fields_are_editable_on_the_web(self):
        handler = PersonProfileHandler()
        assert set(handler.JSON_FIELD_SPECS) == set(JSON_FIELDS + HISTORY_FIELDS)
        assert handler.JSON_FIELD_SPECS["Company"].title == "工作經歷"
        # 網頁新增一筆時預填今天的標記
        schema = handler.JSON_FIELD_SPECS["Interests"].item.model_json_schema()
        assert schema["properties"]["added"]["x-default"] == "today"
        # 「隱藏」定義在基底類別，表單上排在最後
        assert list(schema["properties"]) == ["value", "added", "ended", "since", "hidden"]

    def test_history_fields_exist_in_the_note_type(self):
        """D1：欄位名不變、不增刪筆記類型的欄位。"""
        assert set(HISTORY_FIELDS) <= set(PERSON_FIELDS)
        assert "Title" in PERSON_FIELDS

    def test_create_form_has_no_system_or_locked_fields(self):
        properties = PersonCreateParams.model_json_schema()["properties"]
        locked = {*JSON_FIELDS, "Photo", "Card_ID", "TG_Bot", "Updated_At", *RETIRED_FIELDS}
        for name in locked:
            assert name not in properties
        # 其餘欄位都在表單上，順序與筆記類型相同（停用的職稱、工作內容不在：都併進工作經歷）
        expected = [n for n in PERSON_FIELDS if n not in locked]
        assert list(properties) == expected

    def test_multi_entry_fields_are_rows_in_the_form(self):
        """會變的欄位裡不是單值的：網頁表單一列一筆（x-ui: list）；單值欄位維持一格文字。"""
        properties = PersonCreateParams.model_json_schema()["properties"]
        rows = {name for name, prop in properties.items() if prop.get("x-ui") == "list"}
        single = {name for name, spec in PERSON_HISTORY_FIELDS.items() if spec.single}
        assert rows == set(PERSON_HISTORY_FIELDS) - single
        assert properties["Languages"]["x-quick"] == ["中文", "日文", "英文"]
        assert properties["Ask_Advice"]["x-item"] == "textarea"
        # 標籤欄位就是會用頓號、逗號切開的那幾個（每筆本來就是短值）
        tags = {name for name, prop in properties.items() if prop.get("x-item") == "tag"}
        assert tags == {name for name, spec in PERSON_HISTORY_FIELDS.items() if spec.split}
        assert "x-ui" not in properties["Residence"]


class TestCreateParams:
    def test_only_display_name_is_required(self):
        assert PersonCreateParams.model_validate({"Display_Name": " 田中さん "}).Display_Name == "田中さん"
        with pytest.raises(ValidationError):
            PersonCreateParams.model_validate({"Display_Name": "  "})

    @pytest.mark.parametrize(
        ("field", "value"),
        [("Birthday", "2/30"), ("Birthday", "五月"), ("Met_Date", "2026-6-7"), ("Closeness", "6"), ("Contact_Cadence", "0"),
         ("Introducer_Note_ID", "abc")],
    )
    def test_rejects_malformed_values(self, field, value):
        with pytest.raises(ValidationError):
            PersonCreateParams.model_validate({"Display_Name": "田中さん", field: value})

    @pytest.mark.parametrize("birthday", ["", "1994-03-15", "--03-15"])
    def test_birthday_formats(self, birthday):
        assert PersonCreateParams.model_validate({"Display_Name": "田中さん", "Birthday": birthday}).Birthday == birthday

    @pytest.mark.parametrize(
        ("typed", "stored"),
        [("1994/3/15", "1994-03-15"), ("1994年3月15日", "1994-03-15"), (" 3/15 ", "--03-15"), ("03-15", "--03-15"),
         ("3月15日", "--03-15"), ("2/29", "--02-29")],
    )
    def test_birthday_year_is_optional(self, typed, stored):
        """生日可以給或省略年份：寫法放寬，存成 YYYY-MM-DD 或 --MM-DD。"""
        assert PersonCreateParams.model_validate({"Display_Name": "田中さん", "Birthday": typed}).Birthday == stored

    def test_unknown_or_locked_fields_rejected(self):
        for field in ("Interactions_JSON", "Photo", "Card_ID", "Nickname"):
            with pytest.raises(ValidationError):
                PersonCreateParams.model_validate({"Display_Name": "田中さん", field: "x"})


class TestCreate:
    def test_fills_system_fields(self):
        anki = PersonAnki()
        fields = _create(anki, Display_Name="田中さん", Company="Geekly", Interests="登山, 精釀啤酒")
        assert fields["Display_Name"] == "田中さん"
        assert re.fullmatch(r"PP_\d{8}_\d{6}_[0-9a-f]{4}", fields["Card_ID"])
        assert fields["TG_Bot"] == "FluencyTidesBot"
        assert fields["Updated_At"] == today_iso()
        for name in JSON_FIELDS:
            assert fields[name] == "[]"
        # 沒填的欄位留空（會變的欄位也是空字串，不是 []：Company 的 [] 會產生空的「認人」卡）
        assert fields["Name_EN"] == ""
        assert fields["Residence"] == ""
        assert anki.added[0].tags == ["PersonProfile", "HandlerGenerated"]

    def test_history_fields_become_lists_dated_today(self):
        """D6：建卡時文字轉成清單、登錄日填今天；興趣等以逗號、頓號切成多筆，其他整段一筆。"""
        anki = PersonAnki()
        fields = _create(anki, Display_Name="田中さん", Company=[{"company": "Geekly", "title": "エンジニア"}],
                         Interests="登山, 精釀啤酒、攝影", Ask_Advice="後端開發，負責 API", Closeness="4")
        today = today_iso()
        assert AnkiJsonFieldManager.parse_field_string(fields["Interests"]) == [
            {"value": v, "added": today, "ended": ""} for v in ("登山", "精釀啤酒", "攝影")
        ]
        assert AnkiJsonFieldManager.parse_field_string(fields["Ask_Advice"]) == [
            {"value": "後端開發，負責 API", "added": today, "ended": ""}
        ]
        assert AnkiJsonFieldManager.parse_field_string(fields["Company"]) == [
            {"company": "Geekly", "title": "エンジニア", "added": today, "ended": ""}
        ]
        assert AnkiJsonFieldManager.parse_field_string(fields["Closeness"])[0]["value"] == "4"
        # 職稱在職位的列裡，Title 不再寫入
        assert fields["Title"] == ""

    def test_rows_become_one_entry_each(self):
        """網頁表單一列一筆：多份工作、多段工作內容；空的列略過、重複的只留一筆。"""
        anki = PersonAnki()
        fields = _create(
            anki, Display_Name="田中さん",
            Company=[{"company": "Geekly", "title": "PM"}, {"company": "", "title": "顧問"}, {"company": " ", "title": ""}],
            Ask_Advice=["後端、API", "帶新人\n面試", "", "後端、API"],
            Languages=["中文", "日文、英文"],
        )
        today = today_iso()
        assert AnkiJsonFieldManager.parse_field_string(fields["Company"]) == [
            {"company": "Geekly", "title": "PM", "added": today, "ended": ""},
            {"company": "", "title": "顧問", "added": today, "ended": ""},
        ]
        # 不切的欄位一列就是一筆（列裡的頓號、換行保留）
        assert [e["value"] for e in AnkiJsonFieldManager.parse_field_string(fields["Ask_Advice"])] == [
            "後端、API", "帶新人\n面試",
        ]
        # 可切的欄位一列裡的頓號照樣切開
        assert [e["value"] for e in AnkiJsonFieldManager.parse_field_string(fields["Languages"])] == ["中文", "日文", "英文"]

    def test_title_is_not_a_create_parameter(self):
        with pytest.raises(ValidationError):
            PersonCreateParams.model_validate({"Display_Name": "田中さん", "Title": "社長"})

    def test_position_rows_reject_unknown_keys(self):
        with pytest.raises(ValidationError):
            PersonCreateParams.model_validate({"Display_Name": "田中さん", "Company": [{"company": "A", "dept": "x"}]})

    def test_allows_duplicate_display_names(self):
        """不同的人可以都叫「田中さん」：建立時不擋首欄位重複。"""
        anki = PersonAnki()
        _create(anki, Display_Name="田中さん")
        assert anki.added[0].options.allowDuplicate is True

    def test_card_ids_differ_within_the_same_second(self):
        assert len({new_card_id() for _ in range(50)}) == 50


class TestUpdate:
    def test_updates_fields_and_stamps_updated_at(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Card_ID="PP_x", Updated_At="2026-01-01")])
        _run(PersonProfileHandler().execute_update(
            _card_service(anki), _relations(), 1, {"action": "update_fields", "fields": {"Hometown": "福岡"}}
        ))
        assert anki.value(1, "Hometown") == "福岡"
        assert anki.value(1, "Updated_At") == today_iso()

    def test_no_change_writes_nothing(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Hometown="福岡", Updated_At="2026-01-01")])
        _run(PersonProfileHandler().execute_update(
            _card_service(anki), _relations(), 1, {"action": "update_fields", "fields": {"Hometown": "福岡"}}
        ))
        assert anki.updated == []
        assert anki.value(1, "Updated_At") == "2026-01-01"

    def test_photo_takes_an_uploaded_image_only(self):
        """backlog F6：網頁上傳照片。只能填 /media 產生的圖片檔名，存成 <img>，並更新 Updated_At。"""
        anki = PersonAnki([person(1, Display_Name="田中さん", Updated_At="2026-01-01")])
        for bad in ("x.jpg", "web_audio_20261114_010203_0a1b2c.mp3"):
            with pytest.raises(MediaFieldInvalidError):
                _run(PersonProfileHandler().execute_update(
                    _card_service(anki), _relations(), 1, {"action": "update_fields", "fields": {"Photo": bad}}
                ))
        assert anki.updated == []
        _run(PersonProfileHandler().execute_update(
            _card_service(anki), _relations(), 1, {"action": "update_fields", "fields": {"Photo": "web_image_20261114_010203_0a1b2c.jpg"}}
        ))
        assert anki.value(1, "Photo") == '<img src="web_image_20261114_010203_0a1b2c.jpg">'
        assert anki.value(1, "Updated_At") != "2026-01-01"

    @pytest.mark.parametrize("field", ["Card_ID", "Interactions_JSON", "Interests", "Company", "Title"])
    def test_locked_fields(self, field):
        anki = PersonAnki([person(1, Display_Name="田中さん", Card_ID="PP_x")])
        with pytest.raises(FieldNotEditableError):
            _run(PersonProfileHandler().execute_update(
                _card_service(anki), _relations(), 1, {"action": "update_fields", "fields": {field: "x"}}
            ))
        assert anki.updated == []


class TestDelete:
    def test_standard_delete(self):
        anki = PersonAnki([person(1, Display_Name="田中さん")])
        _run(PersonProfileHandler().execute_delete(_card_service(anki), _relations(), 1))
        assert anki.deleted == [1]


# =============================================================================
# 具名動作（§3.11）
# =============================================================================


def _act(anki: PersonAnki, note_id: int, **parameters) -> None:
    _run(PersonProfileHandler().execute_update(_card_service(anki), _relations(), note_id, parameters))


def _list(anki: PersonAnki, note_id: int, field: str) -> list:
    return AnkiJsonFieldManager.parse_field_string(anki.value(note_id, field))


FOLLOWUPS = [
    {"added": "2026-10-01", "item": "N1 考得如何？", "type": "ask", "due": "2026-12-07", "status": "open"},
    {"added": "2026-10-01", "item": "介紹 Ken 給他", "type": "my_promise", "status": "open"},
]


class TestFingerprint:
    def test_matches_the_card_template(self):
        """模板的 itemFingerprint 在瀏覽器算出的值（P0 範例資料）。"""
        assert item_fingerprint(FOLLOWUPS[0]) == "14vynru"
        assert item_fingerprint(FOLLOWUPS[1]) == "r1tbnf"

    def test_non_dict_items_do_not_crash(self):
        assert item_fingerprint("x") == item_fingerprint({})


class TestActions:
    def test_add_interaction_moves_last_contact_forward_only(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interactions_JSON="[]", Last_Contact="2026-09-01")])
        _act(anki, 1, action="add_interaction", item={"date": "2026-10-01", "topics": "轉職", "place": ""})
        assert _list(anki, 1, "Interactions_JSON") == [{"date": "2026-10-01", "topics": "轉職"}]
        assert anki.value(1, "Last_Contact") == "2026-10-01"
        assert anki.value(1, "Updated_At") == today_iso()

        _act(anki, 1, action="add_interaction", item={"date": "2026-08-01", "topics": "以前的事"})
        assert anki.value(1, "Last_Contact") == "2026-10-01"
        assert len(_list(anki, 1, "Interactions_JSON")) == 2

    def test_add_interaction_validates(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interactions_JSON="[]")])
        with pytest.raises(InvalidNoteFieldsError):
            _act(anki, 1, action="add_interaction", item={"date": "10/01", "topics": "x"})
        with pytest.raises(InvalidNoteFieldsError):
            _act(anki, 1, action="add_interaction", item={"date": "2026-10-01"}, extra="x")
        assert anki.updated == []

    def test_add_followup_defaults(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Followups_JSON="[]")])
        _act(anki, 1, action="add_followup", item={"item": "N1 考得如何？"})
        assert _list(anki, 1, "Followups_JSON") == [
            {"item": "N1 考得如何？", "type": "ask", "status": "open", "added": today_iso()}
        ]

    def test_set_followup_status_by_fingerprint(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Followups_JSON=json.dumps(FOLLOWUPS))])
        _act(anki, 1, action="set_followup_status", index=1, fingerprint="r1tbnf", status="done")
        assert [f["status"] for f in _list(anki, 1, "Followups_JSON")] == ["open", "done"]

    def test_stale_index_found_by_fingerprint(self):
        """卡片上的序號過時（前面的被刪掉了）：依指紋找到同一筆。"""
        anki = PersonAnki([person(1, Display_Name="田中さん", Followups_JSON=json.dumps(FOLLOWUPS[1:]))])
        _act(anki, 1, action="set_followup_status", index=1, fingerprint="r1tbnf", status="done")
        assert _list(anki, 1, "Followups_JSON")[0]["status"] == "done"

    def test_changed_item_is_not_touched(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Followups_JSON=json.dumps(FOLLOWUPS))])
        with pytest.raises(JsonItemChangedError):
            _act(anki, 1, action="remove_item", field="Followups_JSON", index=0, fingerprint="zzzz")
        assert anki.updated == []

    def test_remove_item(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Followups_JSON=json.dumps(FOLLOWUPS))])
        _act(anki, 1, action="remove_item", field="Followups_JSON", index=0, fingerprint="14vynru")
        assert [f["item"] for f in _list(anki, 1, "Followups_JSON")] == ["介紹 Ken 給他"]

    def test_add_item_to_generic_lists_only(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Gifts_JSON="[]")])
        _act(anki, 1, action="add_item", field="Gifts_JSON", item={"item": "鳳梨酥", "date": "2026-09-20"})
        assert _list(anki, 1, "Gifts_JSON") == [{"item": "鳳梨酥", "direction": "given", "date": "2026-09-20"}]
        with pytest.raises(InvalidNoteFieldsError):
            _act(anki, 1, action="add_item", field="Gifts_JSON", item={"date": "2026-09-20"})
        with pytest.raises(InvalidNoteFieldsError):
            _act(anki, 1, action="add_item", field="Interactions_JSON", item={"date": "2026-09-20"})

    def test_set_photo(self):
        anki = PersonAnki([person(1, Display_Name="田中さん")])
        _act(anki, 1, action="set_photo", filename="person_PP_x_20261024.jpg")
        assert anki.value(1, "Photo") == '<img src="person_PP_x_20261024.jpg">'
        with pytest.raises(InvalidNoteFieldsError):
            _act(anki, 1, action="set_photo", filename='x.jpg" onerror="alert(1)')
        _act(anki, 1, action="set_photo", filename="")
        assert anki.value(1, "Photo") == ""

    @pytest.mark.parametrize(
        "parameters",
        [
            {"action": "add_interaction", "item": {"date": "2026-10-01", "topics": "轉職"}},
            {"action": "add_followup", "item": {"item": "N1 考得如何？"}},
            {"action": "set_followup_status", "index": 0, "fingerprint": "14vynru", "status": "done"},
            {"action": "add_item", "field": "Gifts_JSON", "item": {"item": "鳳梨酥"}},
            {"action": "remove_item", "field": "Followups_JSON", "index": 0, "fingerprint": "14vynru"},
            {"action": "set_photo", "filename": "p.jpg"},
        ],
        ids=lambda p: p["action"],
    )
    def test_each_action_is_one_write(self, parameters):
        """清單、Last_Contact、Updated_At 在同一次寫入：中途失敗時不會只寫了一半（重試才不會重複）。"""
        anki = PersonAnki([person(1, Display_Name="田中さん", Followups_JSON=json.dumps(FOLLOWUPS), Gifts_JSON="[]",
                                  Interactions_JSON="[]", Last_Contact="2026-09-01")])
        _act(anki, 1, **parameters)
        (( _, fields),) = anki.updated
        assert fields["Updated_At"] == today_iso()
        if parameters["action"] == "add_interaction":
            assert fields["Last_Contact"] == "2026-10-01" and "Interactions_JSON" in fields

    def test_zero_in_extra_keys_is_kept(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Gifts_JSON="[]")])
        _act(anki, 1, action="add_item", field="Gifts_JSON", item={"item": "鳳梨酥", "count": 0, "flag": False})
        assert _list(anki, 1, "Gifts_JSON") == [{"item": "鳳梨酥", "direction": "given", "count": 0}]

    def test_declared_actions(self):
        assert set(PersonProfileHandler.CAPABILITIES.actions) == {
            "add_interaction", "add_followup", "set_followup_status", "add_item", "set_goal_status", "add_history",
            "set_history_status", "edit_position", "edit_history_period", "edit_item", "set_hidden", "remove_item", "set_photo",
            "move_item", "set_toggle",
        }


# =============================================================================
# 會變的欄位（登錄日計畫書 §4.1、D5、D6）
# =============================================================================


def _entry(value: str, added: str = "2026-01-01", ended: str = "") -> dict[str, str]:
    return {"value": value, "added": added, "ended": ended}


class TestHistory:
    def test_add_dates_today_and_ignores_given_dates(self):
        anki = PersonAnki([person(1, Display_Name="田中さん")])
        _act(anki, 1, action="add_history", field="Praise", item={"value": "簡報很清楚", "added": "1999-01-01",
                                                                  "ended": "1999-01-02"})
        assert _list(anki, 1, "Praise") == [_entry("簡報很清楚", today_iso())]
        assert anki.value(1, "Updated_At") == today_iso()

    def test_split_fields_add_several_and_skip_current_duplicates(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps([_entry("登山")]))])
        _act(anki, 1, action="add_history", field="Interests", item={"value": "登山、攝影, 咖啡"})
        assert [e["value"] for e in _list(anki, 1, "Interests")] == ["登山", "攝影", "咖啡"]

    def test_duplicates_within_one_add_are_stored_once(self):
        anki = PersonAnki([person(1, Display_Name="田中さん")])
        _act(anki, 1, action="add_history", field="Interests", item={"value": "登山、登山"})
        assert [e["value"] for e in _list(anki, 1, "Interests")] == ["登山"]

    def test_ended_duplicate_can_be_added_again(self):
        anki = PersonAnki([person(1, Display_Name="田中さん",
                                  Interests=json.dumps([_entry("攝影", ended="2026-05-01")]))])
        _act(anki, 1, action="add_history", field="Interests", item={"value": "攝影"})
        items = _list(anki, 1, "Interests")
        assert [(e["value"], e["ended"]) for e in items] == [("攝影", "2026-05-01"), ("攝影", "")]

    def test_single_value_field_ends_the_current_one(self):
        """D5：現居地、時區、關係、親密度新增時，原本有效的那筆劃掉（失效日＝今天）。"""
        old = [_entry("大阪", ended="2025-03-01"), _entry("東京")]
        anki = PersonAnki([person(1, Display_Name="田中さん", Residence=json.dumps(old))])
        _act(anki, 1, action="add_history", field="Residence", item={"value": "橫濱"})
        assert _list(anki, 1, "Residence") == [
            _entry("大阪", ended="2025-03-01"), _entry("東京", ended=today_iso()), _entry("橫濱", today_iso()),
        ]

    def test_single_value_same_as_current_changes_nothing(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Residence=json.dumps([_entry("東京")]))])
        with pytest.raises(InvalidNoteFieldsError, match="已經有「東京」"):
            _act(anki, 1, action="add_history", field="Residence", item={"value": "東京"})
        assert _list(anki, 1, "Residence") == [_entry("東京")]

    def test_positions_are_not_single_value(self):
        """D5：職位可能同時有兩份，新增不會自動劃掉。"""
        anki = PersonAnki([person(1, Display_Name="田中さん",
                                  Company=json.dumps([{"company": "A 社", "title": "", "added": "", "ended": ""}]))])
        _act(anki, 1, action="add_history", field="Company", item={"company": "B 社", "title": "顧問"})
        items = _list(anki, 1, "Company")
        assert [(e["company"], e["ended"]) for e in items] == [("A 社", ""), ("B 社", "")]
        assert items[1] == {"company": "B 社", "title": "顧問", "added": today_iso(), "ended": ""}

    @pytest.mark.parametrize(
        ("field", "item"),
        [("Closeness", {"value": "6"}), ("Interests", {"value": "  "}), ("Company", {"company": "", "title": ""}),
         ("Hometown", {"value": "福岡"}), ("Followups_JSON", {"value": "x"})],
    )
    def test_invalid_adds(self, field, item):
        anki = PersonAnki([person(1, Display_Name="田中さん")])
        with pytest.raises(InvalidNoteFieldsError):
            _act(anki, 1, action="add_history", field=field, item=item)
        assert anki.updated == []

    def test_end_and_restore_by_fingerprint(self):
        items = [_entry("登山"), _entry("攝影")]
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps(items))])
        fingerprint = item_fingerprint(items[1])
        # 序號過時（卡片還沒同步）也依指紋找到同一筆
        _act(anki, 1, action="set_history_status", field="Interests", index=0, fingerprint=fingerprint, ended=True)
        assert [e["ended"] for e in _list(anki, 1, "Interests")] == ["", today_iso()]
        _act(anki, 1, action="set_history_status", field="Interests", index=1, fingerprint=fingerprint, ended=False)
        assert [e["ended"] for e in _list(anki, 1, "Interests")] == ["", ""]

    def test_ending_twice_keeps_the_first_date(self):
        items = [_entry("攝影", ended="2026-05-01")]
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps(items))])
        _act(anki, 1, action="set_history_status", field="Interests", index=0, fingerprint=item_fingerprint(items[0]),
             ended=True)
        assert _list(anki, 1, "Interests")[0]["ended"] == "2026-05-01"

    def test_fingerprint_matches_the_card_template(self):
        """模板 itemFingerprint 在 node 算出的值。"""
        assert item_fingerprint({"value": "攝影", "added": "2026-11-01", "ended": ""}) == "1ks3weh"
        assert item_fingerprint({"company": "Geekly", "title": "エンジニア", "added": "", "ended": ""}) == "195wj2i"

    def test_removing_the_last_entry_blanks_the_field(self):
        items = [_entry("東京")]
        anki = PersonAnki([person(1, Display_Name="田中さん", Residence=json.dumps(items))])
        _act(anki, 1, action="remove_item", field="Residence", index=0, fingerprint=item_fingerprint(items[0]))
        assert anki.value(1, "Residence") == ""

    def test_web_write_of_empty_list_blanks_the_field(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Company="[]")])
        _run(PersonProfileHandler().after_json_update(_card_service(anki), 1, "Company", []))
        assert anki.value(1, "Company") == ""
        assert anki.value(1, "Updated_At") == today_iso()

    def test_legacy_text_is_not_overwritten(self):
        """還沒轉換的舊文字：不覆寫（免得蓋掉資料），訊息說是哪一欄、請先跑轉換腳本。"""
        from app.core.exceptions import AnkiFieldCorruptedError

        anki = PersonAnki([person(1, Display_Name="田中さん", Interests="登山、攝影")])
        with pytest.raises(AnkiFieldCorruptedError, match="「興趣」.*migrate_history_fields"):
            _act(anki, 1, action="add_history", field="Interests", item={"value": "咖啡"})
        assert anki.updated == []

    def test_malformed_entry_cannot_be_ended(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Interests=json.dumps(["登山"]))])
        with pytest.raises(InvalidNoteFieldsError):
            _act(anki, 1, action="set_history_status", field="Interests", index=0, ended=True)
        assert anki.updated == []

    def test_title_can_be_cleared_but_not_written(self):
        anki = PersonAnki([person(1, Display_Name="田中さん", Title="PM")])
        with pytest.raises(FieldNotEditableError, match="工作經歷"):
            _act(anki, 1, action="update_fields", fields={"Title": "部長"})
        _act(anki, 1, action="update_fields", fields={"Title": ""})
        assert anki.value(1, "Title") == ""
