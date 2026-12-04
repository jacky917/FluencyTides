"""卡面語音頭像的長按選單（``aud`` 連結）和後端的契約：範本給的欄位與位置格式，就是 ``delete_audio`` 收的那些。

Contract tests between the card templates' long-press audio menu and the backend. A template that names a field the
card's ``delete_audio`` refuses would only answer "連結不支援" in Telegram, which no other test would notice.
"""

import re
from pathlib import Path

import pytest

from app.services.task_handlers.registry import handler_registry
from app.services.task_handlers.shared.audio_actions import DELETE_AUDIO, in_references

MODEL_DIR = Path("app/anki_models")

#: The templates holding the long-press helpers, and the note type each belongs to.
#: 放長按函式的範本，以及它屬於哪種筆記。
HELPER_TEMPLATES = {
    "Speaking_Coach_Dark_front.html": "Speaking_Coach_Dark",
    "Speaking_Trilingual_Dark_front.html": "Speaking_Trilingual_Dark",
    "Expression_Master_Dark_back.html": "Expression_Master_Dark",
    "Expression_Micro_Dark_back.html": "Expression_Micro_Dark",
}
#: Every template that draws audio avatars, and the note type whose handler must accept its fields.
#: 畫語音頭像的範本，以及哪種筆記的 handler 要收它的欄位。
AVATAR_TEMPLATES = {
    **HELPER_TEMPLATES,
    "Speaking_Coach_Dark_back.html": "Speaking_Coach_Dark",
    "Speaking_Trilingual_Dark_back.html": "Speaking_Trilingual_Dark",
}


def source(name: str) -> str:
    return (MODEL_DIR / name).read_text(encoding="utf-8")


def helper_block(text: str) -> str:
    start = text.index("    var SC_LONG_PRESS_MS")
    return text[start : text.index("\n    }\n", text.index("function scLongPressAudio", start)) + 7]


def avatar_calls(text: str) -> list[tuple[str, str]]:
    """Every ``scCreateAvatarBtn(item, index, field, slot)`` call: (field expression, slot expression)."""
    calls = re.findall(r"scCreateAvatarBtn\([^,()]+(?:\[[^\]]+\])?, [^,]+, ([^,]+), ([^)]+\)?)\)", text)
    return [call for call in calls if call != ("fieldName", "slot")]  # 定義本身


def field_names(expression: str) -> set[str]:
    """The field names a field expression can give (``'References_' + suffix`` gives the three languages)."""
    if expression == "'References_' + suffix":
        return {f"References_{lang}" for lang in ("ZH", "JA", "EN")}
    match = re.fullmatch(r"'(\w+)'", expression)
    assert match, expression
    return {match.group(1)}


def test_the_helpers_are_the_same_in_every_template():
    blocks = {name: helper_block(source(name)) for name in HELPER_TEMPLATES}
    assert len(set(blocks.values())) == 1, "四份 scLongPressAudio 要一模一樣（改一份時一起改）"


@pytest.mark.parametrize(("name", "model"), AVATAR_TEMPLATES.items())
def test_every_avatar_gets_a_menu_the_backend_accepts(name, model):
    text = source(name)
    calls = avatar_calls(text)
    assert calls, f"{name} 的語音頭像都要能長按"
    # 每個呼叫（定義除外）都帶欄位與位置：漏帶的頭像就不能長按
    assert len(calls) == text.count("scCreateAvatarBtn(") - text.count("function scCreateAvatarBtn(")
    handler = handler_registry.handler_for_note_type(model)
    for field_expr, slot_expr in calls:
        for field in field_names(field_expr):
            # 參考回答的欄位位置寫成「回答_語音」，其他是一個數字（與 bot 的 audio_menu._place 一致）
            assert ("+ '_' +" in slot_expr) == in_references(field), (name, field, slot_expr)
            handler.parse_action(
                {"action": DELETE_AUDIO, "field_name": field, "index": 0, "audio_index": 0 if in_references(field) else None}
            )


def test_the_link_uses_the_aud_prefix_and_the_card_id():
    block = helper_block(source("Speaking_Coach_Dark_front.html"))
    assert "'aud-' + fieldName + '-' + slot + '-' + encodeURIComponent(cardId)" in block


@pytest.mark.parametrize("name", HELPER_TEMPLATES)
def test_the_click_after_a_long_press_does_not_play(name):
    assert "if (btn.lpFired) {" in source(name)


@pytest.mark.parametrize(
    "name",
    ["Speaking_Coach_Dark_style.css", "Speaking_Trilingual_Dark_style.css", "Expression_Master_Dark_style.css",
     "Expression_Micro_Dark_style.css"],
)
def test_the_press_is_visible(name):
    css = source(name)
    assert ".avatar-btn.lp-audio.lp-active" in css and "animation: none" in css and "transition: border-color 3s linear" in css
