"""Decide whether a game's child cards use the official Chinese text.

判斷一款遊戲的子卡台詞是否改用官方繁體中文。

Shared by the JP_VerbPair and JP_CoreVerb child card scripts
(docs/wip/official_zh_translation_FEAT_2026-12-02.md).

JP_VerbPair 與 JP_CoreVerb 的子卡腳本共用
（docs/wip/official_zh_translation_FEAT_2026-12-02.md）。
"""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from scripts.common.database.corpus_repository import list_game_ids

logger = logging.getLogger(__name__)


async def official_zh_enabled(
    session: AsyncSession,
    game_id: str,
    configured_games: frozenset[str],
) -> bool:
    """Return whether ``game_id`` is listed in ``JP_OFFICIAL_ZH_GAMES``.

    回傳 ``game_id`` 是否列在 ``JP_OFFICIAL_ZH_GAMES`` 裡。

    Configured ids that ``game_profiles`` does not have are logged as a
    warning, since a misspelt id silently turns the feature off for that
    game.

    設定裡有 ``game_profiles`` 沒有的代號時記一筆 warning，因為拼錯的代號
    會讓那款遊戲在沒有任何提示的情況下改回全部由 LLM 翻。

    Args:
        session: the corpus async session
            語料庫 async session
        game_id: the game whose cards are being made
            這次要產卡的遊戲代號
        configured_games: the game ids parsed from ``JP_OFFICIAL_ZH_GAMES``;
            may be empty
            從 ``JP_OFFICIAL_ZH_GAMES`` 解析出的遊戲代號，可為空

    Returns:
        ``True`` when the game's lines should use the official Chinese text
        這款遊戲的台詞要改用官方中文時為 ``True``
    """
    if configured_games:
        unknown = sorted(configured_games - set(await list_game_ids(session)))
        if unknown:
            logger.warning("JP_OFFICIAL_ZH_GAMES 裡有 game_profiles 沒有的遊戲代號（可能拼錯）：%s", unknown)
    return game_id in configured_games
