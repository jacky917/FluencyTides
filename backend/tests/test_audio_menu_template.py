"""The more button (⋯) of the card faces' avatar rows, against the backend's ``amenu`` menu.

卡面頭像列的「⋯」（更多）按鈕和後端 ``amenu`` 選單的契約。

The more button (⋯) replaced the "＋" and the long press of an avatar (iPhone's AnkiMobile only opens links the user taps,
so a long press could never open Telegram). Each more links ``amenu-{field}-{index}-{Card_ID}``; a field the card
refuses would only answer "連結不支援" in Telegram, which no other test would notice.

「⋯」（更多）取代了「＋」與長按頭像（iPhone 的 AnkiMobile 只讓使用者點的連結跳出去，長按永遠開不了 TG）。每個「⋯」連到
``amenu-{欄位}-{位置}-{Card_ID}``；卡片不收的欄位在 TG 只會回「連結不支援」，其他測試不會發現。
"""

import re
from pathlib import Path

import pytest

from app.bot.handlers.audio_menu import _row_index
from app.services.task_handlers.registry import handler_registry
from app.services.task_handlers.shared.audio_actions import DELETE_AUDIO, in_references

MODEL_DIR = Path("app/anki_models")

#: The templates with a more button, and the note type each belongs to.
#: 有「⋯」的範本，以及它屬於哪種筆記。
WRENCH_TEMPLATES = {
    "Speaking_Coach_Dark_front.html": "Speaking_Coach_Dark",
    "Speaking_Coach_Dark_back.html": "Speaking_Coach_Dark",
    "Speaking_Trilingual_Dark_back.html": "Speaking_Trilingual_Dark",
}


def source(name: str) -> str:
    return (MODEL_DIR / name).read_text(encoding="utf-8")


def more_calls(text: str) -> list[tuple[str, str]]:
    """Every ``scCreateTgBtn('amenu', field, index, …)`` call: (field expression, index expression)."""
    return re.findall(r"scCreateTgBtn\('amenu', ([^,]+), ([^,]+), moreIcon", text)


def field_names(expression: str) -> set[str]:
    """The field names a field expression can give (``'References_' + suffix`` gives the three languages)."""
    if expression == "'References_' + suffix":
        return {f"References_{lang}" for lang in ("ZH", "JA", "EN")}
    match = re.fullmatch(r"'(\w+)'", expression)
    assert match, expression
    return {match.group(1)}


@pytest.mark.parametrize(("name", "model"), WRENCH_TEMPLATES.items())
def test_every_more_button_links_a_field_the_backend_accepts(name, model):
    text = source(name)
    calls = more_calls(text)
    assert len(calls) == 1, f"{name} 的頭像列要有一個「⋯」"
    handler = handler_registry.handler_for_note_type(model)
    for field_expr, index_expr in calls:
        for field in field_names(field_expr):
            # 參考回答的欄位帶回答的位置（變數），音檔清單帶 none（和後端 _row_index 相同）
            assert (index_expr != "'none'") == in_references(field), (name, field, index_expr)
            assert _row_index(field, "0" if in_references(field) else "none")[0]
            handler.parse_action(
                {"action": DELETE_AUDIO, "field_name": field, "index": 0, "audio_index": 0 if in_references(field) else None}
            )


@pytest.mark.parametrize("name", WRENCH_TEMPLATES)
def test_the_more_button_is_the_last_button_and_replaces_the_plus(name):
    text = source(name)
    assert "scCreateTgBtn('addaudio'" not in text, "「＋」已改成「⋯」"
    tts = text.index("appendChild(ttsBtn)")
    tool = text.index("appendChild(toolBtn)")
    assert tts < tool, "「⋯」要在 AI 的右邊（最右）"


def test_no_template_keeps_the_long_press():
    for path in MODEL_DIR.glob("*_Dark_*.html"):
        if path.name.startswith("Person_Profile"):
            continue  # 人脈卡的長按是另一套（清單一筆、文字欄位）
        text = path.read_text(encoding="utf-8")
        assert "scLongPressAudio" not in text and "lpFired" not in text, path.name


@pytest.mark.parametrize(
    ("field", "index", "card_id"),
    [
        ("Prompt_Audios", "none", "sc-" + "f" * 32),  # 對話卡的 Card_ID
        ("References", "99", "sc-" + "f" * 32),
        ("References_JA", "99", "st-1786801473454-7ac961c7"),  # 三語卡的 Card_ID
    ],
)
def test_the_link_fits_telegrams_start_parameter(field, index, card_id):
    """Telegram 的 /start 參數最多 64 個字元。"""
    assert len(f"amenu-{field}-{index}-{card_id}") <= 64
