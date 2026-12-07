"""動詞子卡的系統提示：世界觀放在系統提示，使用者提示不再帶。

Tests for the verb child cards' system prompt: the worldview sits in the
system prompt, where it can be cached, and no longer in the user prompt.
"""

from pathlib import Path

import pytest

from app.core.template_engine import TemplateEngine
from app.services.task_handlers.shared import official_translation as ot
from app.services.task_handlers.shared.child_card_system import child_card_system_prompt

ROLE = "你是一位專業的日語教師，專長是將遊戲/小說台詞拆解為克漏字填空與上下文閱讀卡。請嚴格根據指定的 JSON 格式輸出。"
TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "app" / "templates"
GAMES = sorted(path.stem for path in (TEMPLATE_DIR / "prompts" / "worldviews").glob("*.j2"))


def test_every_game_has_a_worldview_file():
    assert len(GAMES) >= 3


@pytest.mark.parametrize("game", GAMES)
def test_system_prompt_is_the_role_then_the_games_worldview(game):
    worldview = (TEMPLATE_DIR / "prompts" / "worldviews" / f"{game}.j2").read_text(encoding="utf-8").strip()

    prompt = child_card_system_prompt(game)

    assert prompt == f"{ROLE}\n\n【世界觀與人物設定】\n{worldview}"
    assert prompt == child_card_system_prompt(game), "同一款遊戲每次都要逐字相同，快取才會命中"


@pytest.mark.parametrize("game", ["", None])
def test_no_game_means_only_the_role(game):
    assert child_card_system_prompt(game) == ROLE


def test_a_game_without_a_worldview_keeps_the_heading():
    assert child_card_system_prompt("存在しないゲーム") == f"{ROLE}\n\n【世界觀與人物設定】"


@pytest.mark.parametrize("template", ["JP_VerbPair_Child.j2", "JP_CoreVerb_Child.j2"])
def test_user_prompt_no_longer_carries_the_worldview(template):
    dialogue = [{"speaker": "A", "text": "見てる", "is_target": True}]
    prompt = TemplateEngine(template_dir=TEMPLATE_DIR).render(
        f"prompts/anki/{template}",
        **ot.prompt_flags(dialogue),
        target_verb="見る",
        source_game=GAMES[0],
        context_text=ot.format_context_line(0, dialogue[0]),
        target_sentence="見てる",
    )

    worldview_start = (TEMPLATE_DIR / "prompts" / "worldviews" / f"{GAMES[0]}.j2").read_text(encoding="utf-8")[:30]
    assert worldview_start not in prompt
    assert "】\n見る\n\n【原始遊戲上下文對話】" in prompt, "目標動詞後面直接接上下文，中間不再有世界觀"


@pytest.mark.parametrize("template", ["JP_VerbPair_Child.j2", "JP_CoreVerb_Child.j2"])
def test_user_prompt_forbids_citing_line_ids(template):
    dialogue = [{"speaker": "A", "text": "見てる", "is_target": True}]
    prompt = TemplateEngine(template_dir=TEMPLATE_DIR).render(
        f"prompts/anki/{template}",
        **ot.prompt_flags(dialogue),
        target_verb="見る",
        source_game=GAMES[0],
        context_text=ot.format_context_line(0, dialogue[0]),
        target_sentence="見てる",
    )

    assert "不要引用句子編號" in prompt, "卡片上看不到 id，解說不能寫「第N句」"
    assert prompt.index("不要引用句子編號") < prompt.index("1. Context"), "規則放在各部分之前，所有欄位都適用"
