"""The system prompt shared by the two kinds of verb child cards.

兩種動詞子卡共用的系統提示。

JP_VerbPair and JP_CoreVerb child cards send the same role sentence and,
when the card comes from a game, that game's worldview. The worldview is
the longest part of each request and identical for every card of one
game, so it lives in the system prompt, where the model provider can
cache it across calls; the user prompt keeps only what changes per card.

JP_VerbPair 與 JP_CoreVerb 的子卡送出同一句角色設定，卡片來自遊戲時再加上該遊戲
的世界觀。世界觀是每次請求中最長的部分，而且同一款遊戲的每張卡都一樣，所以放在
系統提示，讓模型商可以跨呼叫快取；使用者提示只留每張卡不同的內容。
"""

from app.core.dependencies import get_template_engine

SYSTEM_TEMPLATE = "prompts/anki/JP_Verb_Child_System.j2"


def child_card_system_prompt(source_game: str | None) -> str:
    """Render the system prompt for a verb child card.

    渲染動詞子卡的系統提示。

    The result depends only on ``source_game``, so every card of one game
    sends byte-for-byte the same system prompt, which is what makes it
    cacheable. A game without a worldview file still gets the heading,
    with nothing under it, as the user prompt did before.

    結果只取決於 ``source_game``，所以同一款遊戲的每張卡送出的系統提示逐位元組相同，
    這樣才能被快取。沒有世界觀檔的遊戲仍然會有標題、底下沒有內容，與以前放在使用者
    提示時一樣。

    Args:
        source_game: the game's Japanese title, which names its worldview
            file; empty or ``None`` when the card does not come from a game
            遊戲的日文標題，也是世界觀檔的檔名；卡片不是來自遊戲時為空字串或 ``None``

    Returns:
        the system prompt, without leading or trailing whitespace
        系統提示，頭尾不含空白
    """
    return get_template_engine().render(SYSTEM_TEMPLATE, source_game=source_game).strip()
