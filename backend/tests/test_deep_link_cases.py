"""TG 深連結解析的共用案例（card_face_deep_links 計畫書 D7）。

Shared deep-link parsing cases: the backend's ``DeepLinkParser`` and the
frontend's ``parseDeepLink`` read the same file, so the two cannot drift.

案例在 repo 根目錄的 ``shared/deep_link_cases.json``；前端的 ``src/lib/deepLinks.test.ts`` 讀同一份。
"""

import json
from pathlib import Path

import pytest

from app.bot.utils.deep_link_parser import PERSON_VERBS, DeepLinkParser
from app.schemas.tg.deep_link import (
    AddAudioAction,
    AudioManageAction,
    AudioMenuAction,
    DeleteEntryAction,
    GenerateCardAction,
    PersonLinkAction,
    RecordAudioAction,
    TTSAudioAction,
)

CASES = json.loads((Path(__file__).resolve().parents[2] / "shared" / "deep_link_cases.json").read_text("utf-8"))

#: 動作前綴 → 解析出的模型類別。
ACTION_TYPES = {
    "rec": RecordAudioAction,
    "recording": RecordAudioAction,
    "del": DeleteEntryAction,
    "addaudio": AddAudioAction,
    "ttsaudio": TTSAudioAction,
    "aud": AudioMenuAction,
    "amenu": AudioManageAction,
    **{prefix: PersonLinkAction for prefix in PERSON_VERBS},
}


@pytest.mark.parametrize("case", CASES["payloads"], ids=lambda case: case["payload"] or "(empty)")
def test_backend_parses_like_the_shared_cases(case):
    action = DeepLinkParser.parse(case["payload"])
    expected = case["parsed"]
    if expected is None:
        assert action is None
        return
    if expected["action"] == "gen":
        assert isinstance(action, GenerateCardAction) and action.target_id == expected["target_id"]
        return
    assert isinstance(action, ACTION_TYPES[expected["action"]])
    assert (action.field_name, action.index, action.card_id) == (expected["field"], expected["index"], expected["card_id"])
    if isinstance(action, PersonLinkAction):
        assert action.verb == PERSON_VERBS[expected["action"]]


def test_every_known_prefix_has_a_case():
    """新增動作前綴時也要補共用案例，前端的解析才會跟著認得。"""
    covered = {case["parsed"]["action"] for case in CASES["payloads"] if case["parsed"]}
    assert set(ACTION_TYPES) <= covered
