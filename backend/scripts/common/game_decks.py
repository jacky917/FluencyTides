"""Deck and tag names for the per-game layer of the verb projects.

自他動詞（JP_VerbPair）與核心動詞（JP_CoreVerb）牌組裡「遊戲」那一層的牌組與標籤命名。

Both projects keep their cards under ``<root deck>::<game title>::<Master|Context|Cloze>``, for example
``日本語::自他動詞::サノバウィッチ::Cloze``. Every script builds these names here instead of concatenating
strings, so the layout is changed in one place. The game title is ``game_profiles.title_ja_jp``.

兩個專案的卡都放在 ``<根牌組>::<遊戲名稱>::<Master|Context|Cloze>`` 底下，例如
``日本語::自他動詞::サノバウィッチ::Cloze``。所有腳本都在這裡組名稱，不自己串字串，之後要改結構只改這一處。
遊戲名稱是 ``game_profiles.title_ja_jp``。
"""

from __future__ import annotations

MASTER_SUBDECK = "Master"
CONTEXT_SUBDECK = "Context"
CLOZE_SUBDECK = "Cloze"

#: Prefix of the tag that records which game a card came from.
#: 記錄卡片來自哪款遊戲的標籤前綴。
GAME_TAG_PREFIX = "Game::"

# Characters with a meaning in Anki deck names or search syntax. The full-width ``＊`` (U+FF0A) is not among them.
# 在 Anki 牌組名稱或搜尋語法裡有特殊意義的字元；全形的 ``＊``（U+FF0A）不在其中。
_FORBIDDEN_IN_TITLE = ('::', '"', "\\", "*", "_")


def validate_game_title(title: str) -> str:
    """Return ``title`` if it can be used as one deck level and tag part.

    回傳可以當作一層牌組名稱與標籤一部分的 ``title``。

    Args:
        title: the Japanese game title, for example ``千恋＊万花``
            遊戲的日文名稱，例如 ``千恋＊万花``

    Returns:
        the same title, unchanged
        原樣的名稱

    Raises:
        ValueError: if the title is empty, has leading or trailing whitespace, contains whitespace, or contains
            ``::``, a double quote, a backslash, or an ASCII ``*`` or ``_``
            若名稱是空的、含空白、或含有 ``::``、雙引號、反斜線、ASCII 的 ``*`` 或 ``_``
    """
    if not title or title != title.strip() or any(ch.isspace() for ch in title):
        raise ValueError(f"遊戲名稱不能是空的或含空白：{title!r}")
    for bad in _FORBIDDEN_IN_TITLE:
        if bad in title:
            raise ValueError(f"遊戲名稱 {title!r} 含有 Anki 牌組或搜尋語法的特殊字元 {bad!r}")
    return title


def game_root_deck(root_deck: str, game_title: str) -> str:
    """Return the deck that holds one game's cards of a project.

    回傳一個專案裡某款遊戲所有卡片的牌組。

    Args:
        root_deck: the project's root deck, for example ``日本語::自他動詞``
            專案的根牌組，例如 ``日本語::自他動詞``
        game_title: the Japanese game title
            遊戲的日文名稱

    Returns:
        ``<root_deck>::<game_title>``, the ``deck_name`` the creators take
        ``<root_deck>::<game_title>``，也就是 creator 收的 ``deck_name``

    Raises:
        ValueError: if ``game_title`` is not a valid deck level, see :func:`validate_game_title`
            若 ``game_title`` 不能當一層牌組名稱
    """
    return f"{root_deck}::{validate_game_title(game_title)}"


def master_deck(root_deck: str, game_title: str) -> str:
    """Return the deck of one game's master cards.

    回傳某款遊戲母卡所在的牌組。

    Args:
        root_deck: the project's root deck
            專案的根牌組
        game_title: the Japanese game title
            遊戲的日文名稱

    Returns:
        ``<root_deck>::<game_title>::Master``
        ``<root_deck>::<game_title>::Master``
    """
    return f"{game_root_deck(root_deck, game_title)}::{MASTER_SUBDECK}"


def child_decks(root_deck: str, game_title: str) -> tuple[str, str]:
    """Return the Context and Cloze decks of one game.

    回傳某款遊戲的 Context 與 Cloze 牌組。

    Args:
        root_deck: the project's root deck
            專案的根牌組
        game_title: the Japanese game title
            遊戲的日文名稱

    Returns:
        a ``(context_deck, cloze_deck)`` tuple
        ``(Context 牌組, Cloze 牌組)`` 元組
    """
    base = game_root_deck(root_deck, game_title)
    return f"{base}::{CONTEXT_SUBDECK}", f"{base}::{CLOZE_SUBDECK}"


def game_tag(game_title: str) -> str:
    """Return the ``Game::`` tag of a game.

    回傳某款遊戲的 ``Game::`` 標籤。

    Args:
        game_title: the Japanese game title
            遊戲的日文名稱

    Returns:
        ``Game::<game_title>``
        ``Game::<game_title>``
    """
    return f"{GAME_TAG_PREFIX}{validate_game_title(game_title)}"


def game_title_from_tag(tag: str) -> str | None:
    """Return the game title in a ``Game::`` tag, or ``None`` for any other tag.

    回傳 ``Game::`` 標籤裡的遊戲名稱；不是這種標籤時回傳 ``None``。

    Args:
        tag: one Anki tag
            一個 Anki 標籤

    Returns:
        the title after the prefix, or ``None`` if the tag does not start with ``Game::`` or has nothing after it
        前綴之後的名稱；標籤不是以 ``Game::`` 開頭或後面沒有內容時為 ``None``
    """
    if tag.startswith(GAME_TAG_PREFIX) and len(tag) > len(GAME_TAG_PREFIX):
        return tag[len(GAME_TAG_PREFIX):]
    return None


async def load_game_title(game_id: str) -> str:
    """Read the Japanese title of a game from ``game_profiles``.

    從 ``game_profiles`` 讀某款遊戲的日文名稱。

    Args:
        game_id: the game id, for example ``SenrenBanka``
            遊戲代號，例如 ``SenrenBanka``

    Returns:
        ``title_ja_jp`` of the game
        該遊戲的 ``title_ja_jp``

    Raises:
        LookupError: if ``game_profiles`` has no such game; the message lists the available ids
            若 ``game_profiles`` 沒有這款遊戲；訊息會列出可用的代號
    """
    from app.infrastructure.database.corpus_database import corpus_async_session_factory
    from scripts.common.database.corpus_repository import get_game_profile

    async with corpus_async_session_factory() as session:
        profile = await get_game_profile(session, game_id)
    return profile.title_ja_jp


async def load_game_titles() -> list[str]:
    """Read the Japanese titles of every game in ``game_profiles``.

    從 ``game_profiles`` 讀每款遊戲的日文名稱。

    Returns:
        the ``title_ja_jp`` of every game, sorted by game id
        每款遊戲的 ``title_ja_jp``，依遊戲代號排序
    """
    from sqlalchemy import text

    from app.infrastructure.database.corpus_database import corpus_async_session_factory

    async with corpus_async_session_factory() as session:
        result = await session.execute(text("SELECT title_ja_jp FROM game_profiles ORDER BY game_id"))
        return [row[0] for row in result.fetchall()]
