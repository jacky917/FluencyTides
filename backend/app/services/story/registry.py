"""Game-adapter registry: ``@register_story_game("<game_id>")`` (modeled on ``task_handlers/registry.py``).

遊戲適配器註冊表：``@register_story_game("<game_id>")``（比照 ``task_handlers/registry.py``）。

Games without an adapter get the default :class:`~app.services.story.base.StoryGame` from :func:`get_story_game`
(serving and config parsing). Code that writes or looks up asset files uses :func:`require_story_game` instead: the
default adapter has no vendor, so its asset root would quietly differ from the game's real folder.

:func:`get_story_game` 對沒有適配器的遊戲回傳預設的 ``StoryGame``（提供素材、解析設定用）。寫入或尋找素材檔的
地方改用 :func:`require_story_game`：預設適配器沒有廠商，素材根目錄會默默和遊戲真正的資料夾不同。
"""

from __future__ import annotations

from typing import Callable, TypeVar

from app.services.story.base import StoryGame

_GAMES: dict[str, StoryGame] = {}
T = TypeVar("T", bound=type[StoryGame])


def register_story_game(game_id: str) -> Callable[[T], T]:
    """Return a class decorator that registers an adapter for ``game_id``.

    回傳把適配器註冊到 ``game_id`` 的類別裝飾器。

    The decorated class is instantiated once, at decoration time, with ``game_id`` set; registering the same
    ``game_id`` again replaces the earlier adapter.

    被裝飾的類別在裝飾時建立一個實例並設定 ``game_id``；同一個 ``game_id`` 再註冊會取代先前的適配器。

    Args:
        game_id: the game id to register under
            要註冊的遊戲代號

    Returns:
        the decorator, which returns the class unchanged
        裝飾器，原樣回傳類別
    """

    def decorator(cls: T) -> T:
        instance = cls()
        instance.game_id = game_id
        _GAMES[game_id] = instance
        return cls

    return decorator


def get_story_game(game_id: str) -> StoryGame:
    """Get the adapter for a game.

    取適配器。

    Args:
        game_id: the game id
            遊戲代號

    Returns:
        the registered adapter, or a new default ``StoryGame`` with ``game_id`` set if none is registered
        註冊的適配器；沒註冊時回傳設定好 ``game_id`` 的新預設 ``StoryGame``
    """
    if game_id in _GAMES:
        return _GAMES[game_id]
    default = StoryGame()
    default.game_id = game_id
    return default


def find_story_game(game_id: str) -> StoryGame | None:
    """Get the registered adapter for a game, without falling back to the default.

    取註冊過的適配器，不退回預設。

    For callers that handle a missing adapter themselves (for example the migration script, which also accepts the
    old ``story/<game_id>`` prefix). Callers that need the asset root use :func:`require_story_game`.

    給自己處理「沒有適配器」的呼叫端（例如遷移腳本，它也接受舊的 ``story/<game_id>`` 開頭）。需要素材根目錄的
    呼叫端用 :func:`require_story_game`。

    Args:
        game_id: the game id
            遊戲代號

    Returns:
        the registered adapter, or ``None`` if none is registered
        註冊的適配器；沒有註冊時為 ``None``
    """
    return _GAMES.get(game_id)


def require_story_game(game_id: str) -> StoryGame:
    """Get the registered adapter for a game, failing if there is none.

    取註冊過的適配器；沒有就報錯。

    Used wherever asset files are written or looked up (imports, game art, card media, extractor defaults): the
    default adapter has no vendor, so it would quietly point at ``story/<game_id>`` instead of the game's real
    folder.

    寫入或尋找素材檔的地方（匯入、宣傳圖、建卡的語音與頭像、擷取器的預設素材資料夾）都用這個：預設適配器
    沒有廠商，會默默指到 ``story/<game_id>``，而不是這款遊戲真正的資料夾。

    Args:
        game_id: the game id
            遊戲代號

    Returns:
        the registered adapter
        註冊的適配器

    Raises:
        LookupError: if no adapter is registered for ``game_id``
            ``game_id`` 沒有註冊適配器時
    """
    game = _GAMES.get(game_id)
    if game is None:
        raise LookupError(
            f"遊戲 {game_id} 沒有遊戲適配器，不知道素材放在哪個廠商資料夾；"
            "請在 backend/app/services/story/games/ 加一個設定 vendor 的適配器"
        )
    return game

def _load_builtin_games() -> None:
    from app.services.story.games import dracu_riot  # noqa: F401 - 註冊副作用
    from app.services.story.games import sabbat_of_the_witch  # noqa: F401 - 註冊副作用
    from app.services.story.games import senren_banka  # noqa: F401 - 註冊副作用


_load_builtin_games()
