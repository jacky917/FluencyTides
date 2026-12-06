"""Base game adapter: the default behavior of every game (D14).

遊戲適配器的基底：每款遊戲的預設行為（D14）。

Game-specific adapters override only what differs (for example route-flag validation or anchor parsing).

各遊戲的適配器只覆寫不同的部分（例如路線旗標的驗證或錨點解析）。
"""

from __future__ import annotations

from typing import Any

from app.schemas.story import StoryConfig
from app.services.story.graph_index import GraphIndex
from app.services.story.repository import LineRecord


class StoryGame:
    """The default game adapter.

    預設的遊戲適配器。
    """

    #: The game id; set at registration.
    #: 遊戲代號；註冊時設定。
    game_id: str = ""
    #: The vendor folder the game's assets sit under (for example ``yuzusoft``); empty puts them right under
    #: ``story/``. Only the adapter decides it, so the database stores paths relative to :meth:`asset_root`.
    #: 這款遊戲的素材放在哪個廠商資料夾底下（例 ``yuzusoft``）；空字串表示直接放在 ``story/`` 底下。
    #: 只由適配器決定，所以資料庫存的是相對於 :meth:`asset_root` 的路徑。
    vendor: str = ""
    #: The config model of this game (may be replaced by a stricter subclass).
    #: 這款遊戲的設定模型（可以換成更嚴格的子類別）。
    config_model: type[StoryConfig] = StoryConfig
    #: The flowchart theme used when the build config names none (``StoryConfig.default_theme`` wins).
    #: 上線版本的設定沒有指定時使用的流程圖主題（以 ``StoryConfig.default_theme`` 為優先）。
    default_theme: str | None = None
    #: The code of the BGM played on the game's title screen (``StoryBgmMap.entry``), taken from the game's
    #: ``SystemConfig.TitleBGM`` or measured during calibration; ``None`` plays nothing on entering the game page.
    #: 遊戲標題畫面播的 BGM 代號（``StoryBgmMap.entry``），取自遊戲的 ``SystemConfig.TitleBGM`` 或校準實測；
    #: ``None`` 表示進遊戲頁時不播。
    title_bgm: str | None = None

    def asset_root(self) -> str:
        """Return the root object key of this game's assets.

        回傳這款遊戲素材的根物件鍵。

        Returns:
            ``story/<vendor>/<game_id>``, or ``story/<game_id>`` when the game has no vendor
            ``story/<vendor>/<game_id>``；沒有廠商時為 ``story/<game_id>``
        """
        return f"story/{self.vendor}/{self.game_id}" if self.vendor else f"story/{self.game_id}"

    def asset_key(self, rel: str) -> str:
        """Join a path relative to the game's asset root onto :meth:`asset_root`.

        把相對於遊戲素材根目錄的路徑接到 :meth:`asset_root` 後面。

        Args:
            rel: the relative path, for example ``thumbs/ab12.jpg`` or ``templates/quick.jpg``. This method does not
                check it: callers pass a fixed folder plus a name that is already validated (``SavesConfig`` checks
                templates, the story service checks thumb, voice and BGM names, scripts use their own file names)
                相對路徑，例 ``thumbs/ab12.jpg``、``templates/quick.jpg``。這裡不檢查：呼叫端傳的是固定的資料夾
                加上已驗證的名稱（樣板由 ``SavesConfig`` 檢查，縮圖、語音、BGM 名稱由劇情服務檢查，腳本用自己的檔名）

        Returns:
            the object key, for example ``story/yuzusoft/SabbatOfTheWitch/thumbs/ab12.jpg``
            物件鍵，例 ``story/yuzusoft/SabbatOfTheWitch/thumbs/ab12.jpg``
        """
        return f"{self.asset_root()}/{rel}"

    def parse_config(self, raw: dict[str, Any]) -> StoryConfig:
        """Validate and parse ``story_builds.config``.

        驗證並解析 ``story_builds.config``。

        Args:
            raw: the stored config
                存下來的設定

        Returns:
            the config parsed with ``config_model``
            以 ``config_model`` 解析後的設定

        Raises:
            ValidationError: if ``raw`` does not match ``config_model``
                若 ``raw`` 不符合 ``config_model``
        """
        return self.config_model.model_validate(raw)

    def save_position(self, line: LineRecord) -> dict[str, Any] | None:
        """Return the story position of a save for ``line``.

        回傳存檔的劇情位置。

        By default this is ``<file name>*<label>`` plus the line's ``point``; a background voice (which has no point)
        uses its playback position ``attrs.plays_at`` instead (D12).

        預設：``<檔名>*<標籤>`` 加上這句的 ``point``；背景語音（沒有 point）改用它的播放位置
        ``attrs.plays_at``（D12）。

        Args:
            line: the line to save at
                要存檔的台詞

        Returns:
            ``{"scene": ..., "point": ...}``, or ``None`` if the line cannot be saved
            ``{"scene": ..., "point": ...}``；不能存時為 ``None``
        """
        if line.point is not None and line.kind != "bgv":
            label = line.label if line.label.startswith("*") else f"*{line.label}"
            return {"scene": f"{line.file_name}{label}", "point": int(line.point)}
        plays_at = (line.attrs or {}).get("plays_at")
        if isinstance(plays_at, dict) and plays_at.get("scene") and plays_at.get("point") is not None:
            return {"scene": str(plays_at["scene"]), "point": int(plays_at["point"])}
        return None

    def save_variables(self, index: GraphIndex, node_key: str, config: StoryConfig,
                       route_preset: str | None) -> dict[str, Any]:
        """Return the game variables of a save.

        回傳存檔的遊戲變數。

        Args:
            index: the graph index of the build
                版本的圖索引
            node_key: the node the save is at
                存檔所在的節點
            config: the game config
                遊戲設定
            route_preset: the route preset to apply on top; ``None`` or empty applies none, and an unknown name
                adds nothing
                要疊上的路線預設；``None`` 或空字串表示不疊，不認得的名稱不會加任何值

        Returns:
            the ``effects`` accumulated along the path to ``node_key``, overlaid with the route preset
            路徑上累加的 ``effects``，再疊上路線預設
        """
        variables = index.path_variables(node_key)
        if route_preset:
            variables.update(config.route_presets.get(route_preset, {}))
        return variables

    def last_text(self, line: LineRecord) -> str:
        """Return the line text shown in the save list, without line breaks.

        回傳存檔清單顯示的台詞（去掉換行）。

        Args:
            line: the saved line
                存檔的台詞

        Returns:
            the Japanese text without line breaks; empty if the line has no Japanese text
            去掉換行的日文台詞；沒有日文時為空字串
        """
        return (line.text_ja or "").replace("\r", "").replace("\n", "")
