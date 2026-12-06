"""Game adapter for 《ドラクリオット！》 (DracuRiot!): only the asset location and default theme so far.

《ドラクリオット！》的遊戲適配器：目前只有素材的位置與預設主題。

The game has no story flowchart yet, but the card scripts find its voices and avatars through the adapter's
``asset_root()``, so it is registered with its vendor. Its flowchart theme is ``dracu-night`` (紅月之夜), set here
because no build config exists yet. Flowchart-specific behavior is added here when its extractor is written.

這款遊戲還沒有劇情流程圖，但建卡腳本靠適配器的 ``asset_root()`` 找語音與頭像，所以先註冊它的廠商。
流程圖主題是 ``dracu-night``（紅月之夜），因為還沒有上線版本的設定，所以設在這裡。
流程圖專屬的行為等寫擷取器時再加在這裡。
"""

from __future__ import annotations

from app.services.story.base import StoryGame
from app.services.story.registry import register_story_game


@register_story_game("DracuRiot")
class DracuRiot(StoryGame):
    """The adapter for 《ドラクリオット！》 (DracuRiot!).

    ドラクリオット！。
    """

    vendor = "yuzusoft"
    default_theme = "dracu-night"
