"""Game adapter for 《ドラクリオット！》 (DracuRiot!): only the differences from the default.

《ドラクリオット！》的遊戲適配器：只放和預設不同的部分。

- The flowchart theme is ``dracu-night`` (紅月之夜); a build config that names a theme still wins.
- Saves use the default variables: the branch flags set along the path (``SetBranchFlags("com03*select3", 1)``,
  the ``effects`` of choice links) are ``f`` variables with the same keys in a real save. The route counters
  (``miu_flag`` and so on) and ``sel3_azu``-style flags are also in ``f`` but are not in the corpus, so a save
  does not carry them (see docs/wip/dracu_riot_flowchart_FEAT_2026-12-06.md).

- 流程圖主題是 ``dracu-night``（紅月之夜）；上線版本的設定有指定主題時以設定為準。
- 存檔用預設的變數：路徑上設定的分歧旗標（``SetBranchFlags("com03*select3", 1)``，選項連接的 ``effects``）
  就是真實存檔 ``f`` 裡同名的變數。路線計數（``miu_flag`` 等）與 ``sel3_azu`` 這類旗標也在 ``f`` 裡，
  但語料庫沒有，所以存檔不帶（見 docs/wip/dracu_riot_flowchart_FEAT_2026-12-06.md）。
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
    #: The title screen plays ``bgm51`` (``SystemConfig.TitleBGM`` in the game's ``default.tjs``).
    #: 標題畫面播 ``bgm51``（遊戲 ``default.tjs`` 的 ``SystemConfig.TitleBGM``）。
    title_bgm = "BGM51"
    default_theme = "dracu-night"
