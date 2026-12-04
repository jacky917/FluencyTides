"""網頁卡面能力的後端測試（card_face_deep_links 計畫書 P1：B1–B6）。

Tests for the backend capabilities behind the card-face buttons: the named
action API, the speaking cards' delete_entry and add_audio, the built-in
avatars, the card-face switches, the person topics API, and the item
fingerprints in the note detail.

Anki 以記憶體裡的假客戶端代替（寫入會套用、標籤與媒體也記在記憶體）；暫存區與頭像目錄改到暫存資料夾。
"""

import base64
import html
import json
from unittest import mock

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.dependencies import get_anki_client, get_relation_service
from app.core.exceptions import InvalidNoteFieldsError, JsonItemChangedError
from app.schemas.anki import AnkiStoreMediaParams
from app.schemas.llm.person_profile import LLMPersonTopicsResult
from app.schemas.person_profile import PERSON_CARD_SECTIONS, TEXT_UNMASKED_TAG, item_fingerprint
from app.services import avatar_service
from app.services import person_profile_topics as topics
from app.services.media_staging import MediaStaging, media_staging
from tests.test_handler_base import _note, _relations
from tests.test_json_field_editor import ApplyingAnki
from tests.test_note_service import _model_note, _run, _service

AUDIO = "web_audio_20261129_101500_aaaaaa.mp3"
IMAGE = "web_image_20261129_101501_bbbbbb.png"
MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x21" + b"\x00" * 32
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

RECORDINGS = [{"date": "2026-11-01", "score": 80}, {"date": "2026-11-02", "score": 90}]
REFERENCES = [{"content": "Nice to meet you.", "audios": []}, {"content": "How are you?"}]
FOLLOWUPS = [{"item": "N1 考得如何？", "type": "ask", "status": "open"}, {"item": "介紹 Ken", "type": "my_promise"}]


class ActionAnki(ApplyingAnki):
    """寫入會套用；另外記住標籤與媒體資料夾。"""

    def __init__(self, notes=()) -> None:
        super().__init__(notes)
        self.media: dict[str, bytes] = {}
        self.deleted_media: list[str] = []

    async def store_media_file(self, params: AnkiStoreMediaParams) -> str:
        self.media[params.filename] = base64.b64decode(params.data or "")
        return params.filename

    async def delete_media_file(self, filename: str) -> None:
        self.deleted_media.append(filename)
        self.media.pop(filename, None)

    async def add_tags(self, notes: list[int], tags: str) -> None:
        for note_id in notes:
            if tags not in self.notes[note_id].tags:
                self.notes[note_id].tags.append(tags)

    async def remove_tags(self, notes: list[int], tags: str) -> None:
        for note_id in notes:
            self.notes[note_id].tags = [tag for tag in self.notes[note_id].tags if tag != tags]

    def items(self, note_id: int, field: str) -> list:
        return json.loads(html.unescape(self.value(note_id, field)))


def _coach(note_id: int = 1, **values: str):
    defaults = {"Prompt": "Hi", "Recordings": json.dumps(RECORDINGS), "References": json.dumps(REFERENCES),
                "Prompt_Audios": "[]"}
    return _model_note(note_id, "Speaking_Coach_Dark", **{**defaults, **values})


def _trilingual(note_id: int = 2, **values: str):
    defaults = {"Prompt": "見面", "Prompt_Audios": "[]", "Recordings_JA": json.dumps(RECORDINGS),
                "References_JA": json.dumps(REFERENCES)}
    return _model_note(note_id, "Speaking_Trilingual_Dark", **{**defaults, **values})


def _person(note_id: int = 3, **values: str):
    return _model_note(note_id, "Person_Profile_Dark", Display_Name="田中さん",
                       Followups_JSON=json.dumps(FOLLOWUPS, ensure_ascii=False), **values)


@pytest.fixture
def staging(tmp_path):
    return MediaStaging(tmp_path / "staging")


@pytest.fixture
def avatars(tmp_path):
    folder = tmp_path / "avatars"
    folder.mkdir()
    (folder / "coach.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg")
    (folder / "綾地寧々.png").write_bytes(PNG)
    (folder / "notes.txt").write_bytes(b"not an avatar")
    with mock.patch.object(avatar_service, "AVATARS_DIR", folder):
        yield folder


@pytest.fixture
def client(staging, avatars):
    from app.main import app

    anki = ActionAnki([_coach(), _trilingual(), _person(), _note(4, Expression="anyway")])
    app.dependency_overrides[get_anki_client] = lambda: anki
    app.dependency_overrides[get_relation_service] = _relations
    try:
        with (
            mock.patch.object(settings, "API_SECRET_KEY", ""),
            mock.patch.object(media_staging, "root", staging.root),
        ):
            test_client = TestClient(app)
            test_client.anki = anki
            yield test_client
    finally:
        app.dependency_overrides.pop(get_anki_client, None)
        app.dependency_overrides.pop(get_relation_service, None)


def _act(client, handler: str, note_id: int, action: str, body: dict | None = None):
    return client.post(f"/api/v1/handlers/{handler}/notes/{note_id}/actions/{action}", json=body or {})


def _error(response) -> tuple[int, str]:
    return response.status_code, response.json().get("error_code")


# =============================================================================
# B1：具名動作 API
# =============================================================================


class TestActionApi:
    def test_success_returns_the_note_after_the_change(self, client):
        response = _act(client, "speaking_coach", 1, "delete_entry",
                        {"field_name": "Recordings", "index": 0, "expected": RECORDINGS[0]})
        assert response.status_code == 200
        body = response.json()
        assert body["note_id"] == 1 and body["handler"] == "speaking_coach" and body["sync_warning"] is None
        recordings = next(f["value"] for f in body["fields"] if f["name"] == "Recordings")
        assert json.loads(html.unescape(recordings)) == RECORDINGS[1:]
        assert client.anki.syncs[-1] == {"raise_errors": True, "force": True}

    def test_invalid_parameters_are_422_with_body_location(self, client):
        response = _act(client, "speaking_coach", 1, "delete_entry", {"field_name": "Context", "index": 0})
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["body", "field_name"]
        response = _act(client, "speaking_coach", 1, "delete_entry", {"field_name": "Recordings", "index": -1})
        assert response.status_code == 422 and response.json()["detail"][0]["loc"][:2] == ["body", "index"]
        # 多餘的鍵、少了必要的鍵
        extra = _act(client, "speaking_coach", 1, "delete_entry", {"field_name": "Recordings", "index": 0, "x": 1})
        assert extra.status_code == 422 and extra.json()["detail"][0]["loc"] == ["body", "x"]
        assert _act(client, "speaking_coach", 1, "delete_entry", {}).status_code == 422
        assert client.anki.updated == [] and client.anki.syncs == []

    def test_note_of_another_handler_is_refused(self, client):
        response = _act(client, "person_profile", 1, "set_toggle", {"name": "text_unmasked", "on": True})
        assert _error(response) == (400, "NOTE_NOT_OWNED_BY_HANDLER")
        assert client.anki.notes[1].tags == [] and client.anki.syncs == []

    def test_action_not_offered_is_refused(self, client):
        assert _error(_act(client, "speaking_coach", 1, "set_photo", {"filename": ""})) == (
            400, "HANDLER_OPERATION_UNSUPPORTED")
        assert _error(_act(client, "vocabulary_mining", 4, "add_audio", {})) == (400, "HANDLER_OPERATION_UNSUPPORTED")
        # 沒有宣告的動作名稱
        assert _error(_act(client, "speaking_coach", 1, "delete_recording", {"index": 0})) == (
            400, "HANDLER_OPERATION_UNSUPPORTED")
        assert client.anki.updated == []

    def test_unknown_handler_and_note(self, client):
        assert _act(client, "nope", 1, "delete_entry").status_code == 404
        assert _error(_act(client, "speaking_coach", 404, "delete_entry", {"field_name": "Recordings", "index": 0}))[0] == 404

    def test_stale_entry_is_409(self, client):
        response = _act(client, "speaking_coach", 1, "delete_entry",
                        {"field_name": "Recordings", "index": 5, "expected": RECORDINGS[0]})
        assert _error(response) == (409, "JSON_ITEM_CHANGED")
        empty = _act(client, "speaking_coach", 1, "delete_entry",
                     {"field_name": "Prompt_Audios", "index": "last", "expected": {"audio": "a.mp3"}})
        assert _error(empty) == (409, "JSON_LIST_EMPTY")
        assert client.anki.updated == []

    def test_web_delete_must_say_which_entry(self, client):
        """網頁刪除一定要帶 expected（看到的那一筆），只給序號會刪到位移後的別筆；TG 可以省略。"""
        response = _act(client, "speaking_coach", 1, "delete_entry", {"field_name": "Recordings", "index": 0})
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["body", "expected"]
        assert client.anki.updated == []

    def test_recordings_are_written_by_tg_only(self, client):
        """錄音只由 TG 的評分流程寫入：網頁呼叫 add_recording 回 400，什麼都不寫。"""
        body = {"recording": {"date": "2026-11-29", "score": 100}}
        assert _error(_act(client, "speaking_coach", 1, "add_recording", body)) == (400, "HANDLER_OPERATION_UNSUPPORTED")
        assert _error(_act(client, "speaking_trilingual", 2, "add_recording", {**body, "lang": "JA"})) == (
            400, "HANDLER_OPERATION_UNSUPPORTED")
        assert client.anki.updated == []

    def test_note_problems_are_reported_before_parameter_problems(self, client):
        """筆記不存在或不歸這個 handler 時，不論 body 是什麼都照實回報（404、400），不是 422。"""
        assert _error(_act(client, "person_profile", 1, "set_toggle", {}))[0] == 400
        assert _error(_act(client, "speaking_coach", 404, "delete_entry", {}))[0] == 404

    def test_action_in_the_body_is_refused(self, client):
        """動作名稱在網址上：body 帶 action（想換成別的動作）回 422，不會被默默蓋掉。"""
        response = _act(client, "speaking_coach", 1, "delete_entry",
                        {"action": "add_audio", "field_name": "Recordings", "index": 0})
        assert response.status_code == 422 and response.json()["detail"][0]["loc"] == ["body", "action"]
        assert client.anki.updated == []

    def test_validation_errors_after_the_write_are_not_422(self, client):
        """寫入之後才拋的 ValidationError（例如解析 Anki 的回應）是伺服器錯誤，不能說成「參數錯了」。"""
        from pydantic import BaseModel, ValidationError

        class Reply(BaseModel):
            noteId: int

        try:
            Reply.model_validate({})
        except ValidationError as exc:
            broken = exc
        from app.services.note_service import NoteService

        with mock.patch.object(NoteService, "get", mock.AsyncMock(side_effect=broken)):
            response = _act(client, "speaking_coach", 1, "delete_entry",
                            {"field_name": "Recordings", "index": 0, "expected": RECORDINGS[0]})
        assert response.status_code == 500

    def test_delete_with_the_entry_seen_refuses_a_shifted_index(self, client):
        """帶上看到的那一筆：連點兩下（或別處刪過）時，第二次不會刪到下一筆。"""
        body = {"field_name": "Recordings", "index": 0, "expected": RECORDINGS[0]}
        assert _act(client, "speaking_coach", 1, "delete_entry", body).status_code == 200
        assert _error(_act(client, "speaking_coach", 1, "delete_entry", body)) == (409, "JSON_ITEM_CHANGED")
        assert client.anki.items(1, "Recordings") == RECORDINGS[1:]

    def test_person_actions_are_reachable(self, client):
        """人脈卡既有的一鍵動作（標成完成、刪除一筆）不必另外開端點。"""
        fp = item_fingerprint(FOLLOWUPS[0])
        response = _act(client, "person_profile", 3, "set_followup_status",
                        {"index": 0, "fingerprint": fp, "status": "done"})
        assert response.status_code == 200
        state = response.json()["json_fields"]["Followups_JSON"]
        assert state["items"][0]["status"] == "done" and state["fingerprints"][0] == fp
        # 人脈卡自己的格式錯誤也是 422（先以動作的模型驗證）
        bad = _act(client, "person_profile", 3, "set_followup_status", {"index": 0, "status": 1})
        assert bad.status_code == 422 and bad.json()["detail"][0]["loc"] == ["body", "status"]


# =============================================================================
# B1、B3：動作的媒體參數
# =============================================================================


class TestActionMedia:
    def test_uploads_are_stored_only_when_the_action_succeeds(self, client, staging):
        staging.put(AUDIO, MP3)
        staging.put(IMAGE, PNG)
        body = {"field_name": "References", "index": 1, "audio": AUDIO, "speaker": "Ken", "avatar": IMAGE}
        response = _act(client, "speaking_coach", 1, "add_audio", body)
        assert response.status_code == 200
        assert client.anki.media == {AUDIO: MP3, IMAGE: PNG}
        assert staging.read(AUDIO) is None and staging.read(IMAGE) is None
        assert client.anki.items(1, "References")[1]["audios"] == [{"audio": AUDIO, "speaker": "Ken", "avatar": IMAGE}]

    def test_failed_action_takes_the_uploads_back(self, client, staging):
        staging.put(AUDIO, MP3)
        body = {"field_name": "References", "index": 7, "audio": AUDIO}
        response = _act(client, "speaking_coach", 1, "add_audio", body)
        assert _error(response) == (409, "JSON_ITEM_CHANGED")
        assert client.anki.media == {} and client.anki.deleted_media == [AUDIO]
        assert staging.read(AUDIO) == MP3  # 修正後可以直接重送
        assert client.anki.updated == []

    def test_invalid_parameters_store_nothing(self, client, staging):
        staging.put(AUDIO, MP3)
        response = _act(client, "speaking_coach", 1, "add_audio", {"field_name": "Notes", "audio": AUDIO})
        assert response.status_code == 422
        assert client.anki.media == {} and staging.read(AUDIO) == MP3

    def test_expired_upload_is_410(self, client):
        response = _act(client, "speaking_coach", 1, "add_audio", {"field_name": "Prompt_Audios", "audio": AUDIO})
        assert _error(response) == (410, "MEDIA_UPLOAD_EXPIRED")
        assert client.anki.updated == []

    @pytest.mark.parametrize(
        ("handler", "note_id", "body"),
        [
            ("speaking_coach", 1, {"field_name": "Prompt_Audios", "audio": IMAGE}),  # 音檔欄填了圖片
            ("speaking_coach", 1, {"field_name": "Prompt_Audios", "audio": AUDIO, "avatar": AUDIO}),  # 頭像填了音檔
            ("person_profile", 3, {"filename": AUDIO}),  # 照片填了音檔
            ("speaking_coach", 1, {"field_name": "Prompt_Audios", "audio": "rec_x.ogg"}),  # 不是網頁上傳
            ("speaking_coach", 1, {"field_name": "Prompt_Audios", "audio": AUDIO, "avatar": "nobody.jpg"}),  # 沒有這個頭像
        ],
        ids=["image-as-audio", "audio-as-avatar", "audio-as-photo", "not-an-upload", "unknown-avatar"],
    )
    def test_media_parameters_must_be_uploads_of_their_kind(self, client, staging, handler, note_id, body):
        staging.put(AUDIO, MP3)
        staging.put(IMAGE, PNG)
        action = "set_photo" if handler == "person_profile" else "add_audio"
        assert _error(_act(client, handler, note_id, action, body)) == (422, "MEDIA_FIELD_INVALID")
        assert client.anki.media == {} and client.anki.updated == []
        assert staging.read(AUDIO) == MP3 and staging.read(IMAGE) == PNG

    def test_photo_upload_through_set_photo(self, client, staging):
        staging.put(IMAGE, PNG)
        assert _act(client, "person_profile", 3, "set_photo", {"filename": IMAGE}).status_code == 200
        assert client.anki.media == {IMAGE: PNG} and client.anki.value(3, "Photo") == f'<img src="{IMAGE}">'

    def test_built_in_avatar_is_copied_into_anki(self, client, staging):
        staging.put(AUDIO, MP3)
        body = {"field_name": "Prompt_Audios", "index": "JA", "audio": AUDIO, "avatar": "綾地寧々.png", "speaker": ""}
        response = _act(client, "speaking_trilingual", 2, "add_audio", body)
        assert response.status_code == 200
        assert client.anki.media["綾地寧々.png"] == PNG
        assert client.anki.items(2, "Prompt_Audios") == [
            {"lang": "JA", "audio": AUDIO, "speaker": "User", "avatar": "綾地寧々.png"}
        ]


# =============================================================================
# B2、B3：口說卡的 delete_entry、add_audio（handler 層，TG 也走這裡）
# =============================================================================


class TestSpeakingActions:
    def test_delete_entry_on_each_field(self):
        anki = ActionAnki([_coach(Prompt_Audios=json.dumps([{"audio": "a.mp3"}, {"audio": "b.mp3"}])), _trilingual()])
        service = _service(anki)
        _run(service.run_action(1, "delete_entry", {"field_name": "References", "index": "last"}))
        _run(service.run_action(1, "delete_entry", {"field_name": "Prompt_Audios", "index": 0}))
        _run(service.run_action(2, "delete_entry", {"field_name": "References_JA", "index": 0}))
        assert anki.items(1, "References") == REFERENCES[:1]
        assert anki.items(1, "Prompt_Audios") == [{"audio": "b.mp3"}]
        assert anki.items(2, "References_JA") == REFERENCES[1:]

    def test_delete_entry_refuses_fields_of_another_card(self):
        anki = ActionAnki([_coach(), _trilingual()])
        with pytest.raises(InvalidNoteFieldsError):
            _run(_service(anki).run_action(1, "delete_entry", {"field_name": "Recordings_JA", "index": 0}))
        with pytest.raises(InvalidNoteFieldsError):
            _run(_service(anki).run_action(2, "delete_entry", {"field_name": "Recordings", "index": 0}))
        assert anki.updated == []

    def test_prompt_audio_inserts_at_a_number_or_appends(self):
        anki = ActionAnki([_coach(Prompt_Audios=json.dumps([{"audio": "a.mp3"}]))])
        service = _service(anki)
        _run(service.run_action(1, "add_audio", {"field_name": "Prompt_Audios", "index": "none", "audio": "z.mp3"}))
        _run(service.run_action(1, "add_audio", {"field_name": "Prompt_Audios", "index": "0", "audio": "y.mp3",
                                                  "speaker": "Ken"}))
        assert [item["audio"] for item in anki.items(1, "Prompt_Audios")] == ["y.mp3", "a.mp3", "z.mp3"]
        assert anki.items(1, "Prompt_Audios")[0] == {"audio": "y.mp3", "speaker": "Ken", "avatar": ""}

    @pytest.mark.parametrize(
        ("note_id", "field", "index"),
        [(1, "Prompt_Audios", "last"), (1, "References", "0"), (2, "Prompt_Audios", "JA"), (2, "References_JA", "1")],
        ids=["coach-prompt", "coach-reference", "trilingual-prompt", "trilingual-reference"],
    )
    def test_every_audio_path_copies_the_built_in_avatar(self, avatars, note_id, field, index):
        """TG 選了內建頭像：四種加音檔的位置都先把頭像存進 Anki，卡面才不會破圖。"""
        anki = ActionAnki([_coach(), _trilingual()])
        _run(_service(anki).run_action(note_id, "add_audio", {"field_name": field, "index": index, "audio": "rec_a.ogg",
                                                             "avatar": "coach.jpg", "speaker": "coach"}))
        assert anki.media["coach.jpg"] == (avatars / "coach.jpg").read_bytes()
        items = anki.items(note_id, field)
        entry = items[-1] if field == "Prompt_Audios" else items[int(index)]["audios"][-1]
        assert {key: entry[key] for key in ("audio", "speaker", "avatar")} == {
            "audio": "rec_a.ogg", "speaker": "coach", "avatar": "coach.jpg"}

    def test_trilingual_prompt_audio_overwrites_the_same_language(self):
        anki = ActionAnki([_trilingual(Prompt_Audios=json.dumps([{"lang": "JA", "audio": "old.mp3"}]))])
        _run(_service(anki).run_action(2, "add_audio", {"field_name": "Prompt_Audios", "index": "JA", "audio": "n.mp3"}))
        assert anki.items(2, "Prompt_Audios") == [{"lang": "JA", "audio": "n.mp3", "speaker": "User", "avatar": ""}]

    @pytest.mark.parametrize(
        ("note_id", "params"),
        [
            (2, {"field_name": "Prompt_Audios", "index": "0", "audio": "a.mp3"}),  # 三語卡的槽位要是語言碼
            (2, {"field_name": "References_JA", "index": "JA", "audio": "a.mp3"}),
            (1, {"field_name": "References", "index": "x", "audio": "a.mp3"}),
            (1, {"field_name": "References", "audio": "../evil.mp3"}),  # 檔名不能帶路徑
            (1, {"field_name": "References", "audio": "a.mp3", "avatar": "<img>"}),
        ],
        ids=["trilingual-prompt-slot", "reference-lang-slot", "bad-slot", "path-in-name", "markup-in-avatar"],
    )
    def test_add_audio_rejects_bad_parameters(self, note_id, params):
        anki = ActionAnki([_coach(), _trilingual()])
        with pytest.raises(InvalidNoteFieldsError):
            _run(_service(anki).run_action(note_id, "add_audio", params))
        assert anki.updated == []

    def test_correction_card_accepts_the_tg_upload_flow(self):
        """TG 上傳語音一定另外送 index、speaker、avatar：外語糾錯卡收下但不使用，照樣寫成 AI 的音檔。"""
        anki = ActionAnki([_model_note(5, "Expression_Master_Dark", Answer_Audios="[]")])
        _run(_service(anki).run_action(5, "add_audio", {"field_name": "Answer_Audios", "index": "none",
                                                        "audio": "rec_a.ogg", "speaker": "User", "avatar": ""}))
        assert anki.items(5, "Answer_Audios") == [{"audio": "rec_a.ogg", "speaker": "AI", "avatar": "none"}]

    def test_reference_audio_on_a_missing_answer_is_refused(self):
        """參考回答不存在時拒絕（JSON_ITEM_CHANGED），什麼都不寫。"""
        anki = ActionAnki([_coach(References="[]")])
        with pytest.raises(JsonItemChangedError):
            _run(_service(anki).run_action(1, "add_audio", {"field_name": "References", "index": "last",
                                                            "audio": "a.mp3"}))
        assert anki.updated == []


# =============================================================================
# B3：內建頭像
# =============================================================================


class TestAvatars:
    def test_list_shows_images_only(self, client):
        response = client.get("/api/v1/avatars")
        assert response.status_code == 200
        assert response.json() == [
            {"filename": "coach.jpg", "speaker": "coach"}, {"filename": "綾地寧々.png", "speaker": "綾地寧々"},
        ]

    def test_read_one_avatar(self, client):
        response = client.get("/api/v1/avatars/綾地寧々.png")
        assert response.status_code == 200 and response.content == PNG
        assert response.headers["content-type"] == "image/png"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-security-policy"].startswith("sandbox")

    @pytest.mark.parametrize("name", ["notes.txt", "nope.jpg", "..%2Fsecret.jpg", "%2E%2E"])
    def test_only_listed_avatars_are_served(self, client, name):
        assert client.get(f"/api/v1/avatars/{name}").status_code == 404

    @pytest.mark.parametrize("name", ["../coach.jpg", "sub/coach.jpg", "..", "", "notes.txt", "My Avatar.png"])
    def test_avatar_path_only_resolves_listed_names(self, avatars, name):
        (avatars / "My Avatar.png").write_bytes(PNG)
        assert avatar_service.avatar_path(name) is None

    def test_tg_photos_stay_on_tg(self, client, avatars, staging):
        """TG 使用者的自訂照片（檔名帶 chat ID）：TG 照樣能選，網頁不列、不給圖、加音檔不能用。"""
        photo = "avatar_123456789_20261129_101500.jpg"
        (avatars / photo).write_bytes(b"\xff\xd8\xff\xe0me")
        assert photo in avatar_service.system_avatars()
        assert photo not in [item["filename"] for item in client.get("/api/v1/avatars").json()]
        assert client.get(f"/api/v1/avatars/{photo}").status_code == 404
        staging.put(AUDIO, MP3)
        body = {"field_name": "Prompt_Audios", "audio": AUDIO, "avatar": photo}
        assert _error(_act(client, "speaking_coach", 1, "add_audio", body)) == (422, "MEDIA_FIELD_INVALID")

    def test_names_a_card_cannot_hold_are_not_listed(self, avatars):
        """含空白、括號的檔名卡片存不下：不列出來，免得選了之後加音檔失敗。"""
        (avatars / "My Avatar.png").write_bytes(PNG)
        (avatars / "a(1).jpg").write_bytes(PNG)
        assert avatar_service.system_avatars() == ["coach.jpg", "綾地寧々.png"]

    def test_tg_photo_becomes_an_avatar(self, avatars):
        """TG 傳來的自訂照片：存進頭像目錄（之後可以再選）與 Anki 的媒體。"""
        anki = ActionAnki()
        name = _run(avatar_service.save_custom_avatar(anki, b"\xff\xd8\xff\xe0photo", 7))
        assert name.startswith("avatar_7_") and name in avatar_service.system_avatars()
        assert anki.media[name] == b"\xff\xd8\xff\xe0photo"

    def test_requires_api_key(self, client):
        with mock.patch.object(settings, "API_SECRET_KEY", "s3cret"):
            assert client.get("/api/v1/avatars").status_code == 401
            assert client.get("/api/v1/avatars/coach.jpg").status_code == 401


# =============================================================================
# B4：卡面開關
# =============================================================================


class TestToggles:
    def test_detail_lists_every_switch(self, client):
        client.anki.notes[3].tags = [TEXT_UNMASKED_TAG, "人脈卡隱藏::Appearance"]
        toggles = client.get("/api/v1/notes/3").json()["toggles"]
        assert toggles[0] == {"name": "text_unmasked", "title": "AI 內文不遮名字", "field": None, "on": True}
        hidden = {t["field"]: t["on"] for t in toggles if t["name"] == "hidden"}
        assert hidden["Appearance"] is True and hidden["Photo"] is False and "Display_Name" in hidden
        # 其他卡片沒有開關
        assert client.get("/api/v1/notes/1").json()["toggles"] == []

    def test_set_toggle_flips_the_tag(self, client):
        response = _act(client, "person_profile", 3, "set_toggle", {"name": "hidden", "field": "Photo", "on": True})
        assert response.status_code == 200
        assert "人脈卡隱藏::Photo" in client.anki.notes[3].tags
        assert {"name": "hidden", "title": "在卡面隱藏", "field": "Photo", "on": True} in response.json()["toggles"]
        _act(client, "person_profile", 3, "set_toggle", {"name": "hidden", "field": "Photo", "on": False})
        assert client.anki.notes[3].tags == []
        _act(client, "person_profile", 3, "set_toggle", {"name": "text_unmasked", "on": True})
        assert client.anki.notes[3].tags == [TEXT_UNMASKED_TAG]

    def test_every_declared_switch_can_be_flipped(self):
        """每個 handler 宣告的每個開關都真的能經 set_toggle 打開、關掉（覆寫 execute_update 的 handler 要轉給基底）。"""
        from app.services.task_handlers.registry import handler_registry

        for handler in handler_registry.all_handlers():
            for toggle in handler.CARD_TOGGLES:
                anki = ActionAnki([_model_note(9, handler.supported_models[0])])
                service = _service(anki)
                for field in toggle.fields or (None,):
                    _run(service.run_action(9, "set_toggle", {"name": toggle.name, "field": field, "on": True}))
                    assert toggle.tag_for(field) in anki.notes[9].tags
                    _run(service.run_action(9, "set_toggle", {"name": toggle.name, "field": field, "on": False}))
                    assert anki.notes[9].tags == []

    @pytest.mark.parametrize(
        "body",
        [
            {"name": "hidden", "field": "Company", "on": True},  # 卡面不能遮的欄位
            {"name": "hidden", "on": True},  # 有欄位的開關一定要指定欄位
            {"name": "text_unmasked", "field": "Photo", "on": True},  # 不分欄位的開關不能指定欄位
            {"name": "LLM::anything", "on": True},  # 只能切換宣告過的開關，不能改任意標籤
        ],
        ids=["not-hideable", "missing-field", "field-on-note-switch", "undeclared"],
    )
    def test_only_declared_switches_can_change(self, client, body):
        response = _act(client, "person_profile", 3, "set_toggle", body)
        assert _error(response) == (422, "INVALID_NOTE_FIELDS")
        assert client.anki.notes[3].tags == [] and client.anki.syncs == []


# =============================================================================
# B5：AI 話題
# =============================================================================


def _topics_result() -> LLMPersonTopicsResult:
    return LLMPersonTopicsResult.model_validate({
        "insight": {"portrait": "田中さん做事細心。", "values": "", "communication": "", "current_state": "",
                    "cautions": ""},
        "topics": [{"title": "N1", "why": "下次要問", "opener": "N1 の準備どう？"}],
    })


class TestTopicsApi:
    URL = "/api/v1/handlers/person_profile/notes/{}/topics"

    @pytest.mark.parametrize(("tags", "masked"), [([], True), ([TEXT_UNMASKED_TAG], False)])
    def test_returns_insight_and_topics(self, client, tags, masked):
        client.anki.notes[3].tags = tags
        with mock.patch.object(topics, "suggest", mock.AsyncMock(return_value=_topics_result())) as suggest:
            response = client.post(self.URL.format(3))
        assert response.status_code == 200
        assert response.json()["topics"][0]["title"] == "N1"
        assert suggest.await_args.kwargs == {"mask_text": masked}
        fields = suggest.await_args.args[0]
        assert fields["Display_Name"] == "田中さん"
        assert client.anki.updated == []  # 只讀不寫

    def test_not_a_person_card(self, client):
        with mock.patch.object(topics, "suggest", mock.AsyncMock()) as suggest:
            assert _error(client.post(self.URL.format(1))) == (400, "NOTE_NOT_OWNED_BY_HANDLER")
            assert client.post(self.URL.format(404)).status_code == 404
        suggest.assert_not_awaited()

    def test_llm_failure_keeps_its_kind(self, client):
        from app.core.exceptions import LLMGenerationError, LLMServiceError

        with mock.patch.object(topics, "suggest", mock.AsyncMock(side_effect=LLMGenerationError("格式不對"))):
            assert client.post(self.URL.format(3)).status_code == 422
        with mock.patch.object(topics, "suggest", mock.AsyncMock(side_effect=LLMServiceError("額度用完"))):
            assert client.post(self.URL.format(3)).status_code == 502

    def test_broken_template_is_500_and_logged_with_traceback(self, client, caplog):
        from app.core.template_engine import TemplateEngineError

        with mock.patch.object(topics, "suggest", mock.AsyncMock(side_effect=TemplateEngineError("模板壞了"))):
            response = client.post(self.URL.format(3))
        assert response.status_code == 500
        [record] = [r for r in caplog.records if "提示詞模板有誤" in r.getMessage()]
        assert record.exc_info is not None


# =============================================================================
# P2 用到的讀取：動作的參數格式、口說卡的清單
# =============================================================================


class TestWebReads:
    def test_handlers_list_the_web_action_schemas(self, client):
        handlers = {h["name"]: h for h in client.get("/api/v1/handlers").json()}
        coach = handlers["speaking_coach"]["action_schemas"]
        assert set(coach) == {"add_audio", "delete_entry", "delete_audio"}  # add_recording 只給 TG
        # 長按頭像刪語音：網頁一定要送回看到的那段
        assert set(coach["delete_audio"]["required"]) == {"field_name", "index", "expected"}
        assert "delete_audio" in handlers["expression_correction"]["action_schemas"]
        delete = coach["delete_entry"]
        assert "action" not in delete["properties"]
        assert delete["properties"]["field_name"]["enum"] == ["Recordings", "References", "Prompt_Audios"]
        assert set(delete["required"]) == {"field_name", "index", "expected"}
        trilingual = handlers["speaking_trilingual"]["action_schemas"]["add_audio"]
        assert "References_JA" in trilingual["properties"]["field_name"]["enum"]
        assert "set_toggle" in handlers["person_profile"]["action_schemas"]
        assert handlers["vocabulary_mining"]["action_schemas"] == {}

    def test_handlers_list_the_card_sections(self, client):
        # 網頁的 psec 靠它找區塊的欄位，和 TG 用同一份
        handlers = {h["name"]: h for h in client.get("/api/v1/handlers").json()}
        assert handlers["person_profile"]["card_sections"] == {k: list(v) for k, v in PERSON_CARD_SECTIONS.items()}
        assert handlers["speaking_coach"]["card_sections"] == {}

    def test_speaking_lists_come_back_parsed(self, client):
        detail = client.get("/api/v1/notes/1").json()
        assert detail["json_fields"]["Recordings"]["items"] == RECORDINGS
        assert detail["json_fields"]["References"]["items"] == REFERENCES
        assert detail["permissions"]["update_json"]["allowed"] is False  # 只能經具名動作寫


# =============================================================================
# B6：項目指紋
# =============================================================================


class TestFingerprints:
    def test_each_item_has_the_card_template_fingerprint(self, client):
        state = client.get("/api/v1/notes/3").json()["json_fields"]["Followups_JSON"]
        assert state["fingerprints"] == [item_fingerprint(item) for item in FOLLOWUPS]
        assert len(state["fingerprints"]) == len(state["items"])

    def test_corrupted_field_has_no_fingerprints(self, client):
        client.anki.notes[3].fields["Followups_JSON"]["value"] = '[{"item": "x"'
        state = client.get("/api/v1/notes/3").json()["json_fields"]["Followups_JSON"]
        assert state["items"] == [] and state["fingerprints"] == [] and state["error"]
