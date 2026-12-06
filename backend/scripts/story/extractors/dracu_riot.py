"""Story-flowchart extractor for DracuRiot!: reads the corpus database and writes a build package.

《ドラクリオット！》的劇情流程圖擷取器：讀 ``fluencytides_corpus``，產生建置包
（docs/wip/dracu_riot_flowchart_FEAT_2026-12-06.md）。

Everything game-specific lives in this file:

- Tabs follow the in-game flowchart (共同路線, 美羽, 莉音, エリナ, ニコラ, 梓). A file's tab is the tab of its
  in-game flowchart nodes (``calib/DR_flowchart_nodes.json``), so the four ``★本編－その１４`` undercover files
  and ``エリナ－その０．５`` stay in the common tab as they do in the game.
- Titles are the in-game flowchart's node titles (``CHAPTER 1-1``, option names such as ``美羽``). A scene node
  takes the node of its first member line: the line's ``attrs.fc_node`` (``currentChartPos``), or else the node
  whose ``scene`` is the line's ``<file>*<label>``.
- Chapters come from ``chapter_label`` (``CHAPTER X-Y`` → ``CHAPTER X``, ``AFTER STORY``).
- The after stories are entered from the title menu once a route is cleared; the calibration observed all five
  entries (``DR_scene_links.json`` ``menu_entries``).
- No route presets yet: the route counters (``miu_flag`` and so on) live in ``f`` but their values per route
  were not measured, so saves carry only the branch flags set along the path (see the adapter
  ``app/services/story/games/dracu_riot.py``).

遊戲專屬的部分都在這個檔案：

- 分頁：照遊戲內流程圖（共同路線、美羽、莉音、エリナ、ニコラ、梓）。檔案的分頁取它在遊戲內流程圖的節點
  （``calib/DR_flowchart_nodes.json``）的分頁，所以四個 ``★本編－その１４`` 臥底檔與 ``エリナ－その０．５``
  和遊戲一樣留在共同路線。
- 標題：遊戲內流程圖的節點標題（``CHAPTER 1-1``、選項名如 ``美羽``）。場景節點取成員第一句的節點：
  那句的 ``attrs.fc_node``（``currentChartPos``），沒有時用 ``scene`` 等於那句 ``<檔名>*<標籤>`` 的節點。
- 章節：台詞的 ``chapter_label``（``CHAPTER X-Y`` → ``CHAPTER X``、``AFTER STORY``）。
- 補充連接：通關後從標題選單進入的 after story；五個入口校準時都實測過（``DR_scene_links.json`` 的
  ``menu_entries``）。
- 還沒有路線預設：路線計數（``miu_flag`` 等）在 ``f`` 裡，但各路線的值沒有實測，所以存檔只帶路徑上
  設定的分歧旗標（見適配器 ``app/services/story/games/dracu_riot.py``）。

The generic graph rules are in ``scripts/story/common/scene_graph.py``.

通用的建圖規則在 ``scripts/story/common/scene_graph.py``。

Usage::

    python backend/scripts/story/extractors/dracu_riot.py --out build/dracu_riot \\
        --template "build/story-assets/story/yuzusoft/DracuRiot/templates/quick.jpg" \\
        --thumbs "build/story-assets/story/yuzusoft/DracuRiot/thumbs" \\
        --voices "build/story-assets/story/yuzusoft/DracuRiot/voices" \\
        --bgm "build/story-assets/story/yuzusoft/DracuRiot/bgm" --enable-bgm-audio
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from scripts.story.common import corpus_db  # noqa: E402
from scripts.story.common.package import write_package  # noqa: E402
from scripts.story.common.scene_graph import (  # noqa: E402
    BuildResult,
    ExtraLink,
    FileRow,
    GameRules,
    LineRow,
    LinkRow,
    SceneRow,
    build_story_graph,
    to_mermaid,
)

from app.infrastructure.krkr import packinone  # noqa: E402
from app.schemas.story import BuildManifest  # noqa: E402
from app.services.story.registry import get_story_game, require_story_game  # noqa: E402

GAME_ID = "DracuRiot"
EXTRACTOR = "dracu_riot@1"
#: The compressed-asset folder, from the repo root; pass ``--material`` when running in a worktree.
#: 壓縮後素材的資料夾，從 repo 根目錄算；在 worktree 裡跑時要用 ``--material`` 指定。
DEFAULT_MATERIAL = (Path(__file__).resolve().parents[4] / "build" / "story-assets"
                    / require_story_game(GAME_ID).asset_root())
#: The save template, relative to the game's asset root (the adapter's ``asset_root()``).
#: 存檔樣板，相對於遊戲素材根目錄（適配器的 ``asset_root()``）。
TEMPLATE_KEY = "templates/quick.jpg"

TABS = [
    {"key": "common", "title": "共通", "titles": {"ja-JP": "共通", "zh-Hant": "共同路線"}, "order": 1, "avatar": None},
    {"key": "miu", "title": "美羽", "titles": {"ja-JP": "美羽", "zh-Hant": "美羽"}, "order": 2, "avatar": None},
    {"key": "rio", "title": "莉音", "titles": {"ja-JP": "莉音", "zh-Hant": "莉音"}, "order": 3, "avatar": None},
    {"key": "eri", "title": "エリナ", "titles": {"ja-JP": "エリナ", "zh-Hant": "艾莉娜"}, "order": 4, "avatar": None},
    {"key": "nic", "title": "ニコラ", "titles": {"ja-JP": "ニコラ", "zh-Hant": "尼古拉"}, "order": 5, "avatar": None},
    {"key": "azu", "title": "梓", "titles": {"ja-JP": "梓", "zh-Hant": "梓"}, "order": 6, "avatar": None},
]
TAB_KEYS = {t["key"] for t in TABS}
#: After stories: (file code, label of the scene that sets ``clear_*``, file code of the after story).
#: The clearing scene is named because a file's last scene is not always it: ニコラ's file ends with
#: replay-only H scenes after the ending.
#: 通關後的 after story：(檔案代號, 設定 ``clear_*`` 的場景標籤, after story 的檔案代號)。明確指定通關場景，
#: 因為檔案的最後一個場景不一定是它：ニコラ的檔案在結局之後還有只在回想裡的 H 場景。
AFTER_STORIES = [("miu10", "miu10_01com", "miu11"), ("rio10", "chapter9-1", "rio11"),
                 ("eri09", "chapter9-2", "eri10"), ("nic05", "chapter8-1", "nic06"), ("azu08", "chapter9-4", "azu09")]
AFTER_FILES = {after for _, _, after in AFTER_STORIES}

EXTRA_LINKS = [
    ExtraLink((end, label), (after, None), kind="unlock", evidence="observed", flags=("unlock",),
              condition_text_ja="クリア後 AFTER STORY", condition_text_zh="通關後 AFTER STORY")
    for end, label, after in AFTER_STORIES
]

CONFIG = {
    "languages": [{"code": "ja-JP", "label": "日本語"}, {"code": "zh-Hant", "label": "繁中"}],
    "default_theme": "dracu-night",
    "line_attrs": [{"key": "is_h", "label": "H", "kind": "flag"}],
    "annotations": {"cards": {"card_types": [
        {"card_type": "jp_core_verb", "label": "核心動詞",
         "note_types": ["JP_CoreVerb_Master_Dark", "JP_Context_Dark", "JP_CoreVerb_Cloze_Dark"]},
        {"card_type": "jp_verb_pair", "label": "自他動詞",
         "note_types": ["JP_VerbPair_Master_Dark", "JP_Context_Dark", "JP_VerbPair_Cloze_Dark"]},
    ]}},
    "saves": {
        "template": TEMPLATE_KEY,
        "slots": [{"id": "quick", "label": "快速存檔", "filename": "data_quick_01.jpg"},
                  {"id": "continue", "label": "繼續遊戲", "filename": "data_continue.jpg"}],
        "install_hint": "關掉遊戲後放到遊戲資料夾的 savedata\\（遊戲只在啟動時找存檔）：快速存檔在遊戲中按 F12；"
                        "data_continue.jpg 在標題畫面按「繼續遊戲」",
    },
    "route_presets": {},
}

_CHAPTER = re.compile(r"chapter\s*(\d+)-(\d+)", re.I)
_FILE_PREFIX = re.compile(r"^(pro|com|miu|rio|eri|nic|azu)")


def load_official_nodes(material: Path) -> list[dict]:
    """Read the in-game flowchart nodes.

    讀遊戲內流程圖的節點。

    Args:
        material: the asset folder of this game
            這款遊戲的素材資料夾

    Returns:
        the rows of ``calib/DR_flowchart_nodes.json``
        ``calib/DR_flowchart_nodes.json`` 的節點

    Raises:
        SystemExit: if the file is missing, not a JSON array, or a node lacks a required key
            若檔案不在、不是 JSON 陣列，或有節點缺少必要的鍵
    """
    path = material / "calib" / "DR_flowchart_nodes.json"
    try:
        nodes = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise SystemExit(f"官方流程圖節點檔不存在：{path}") from e
    except json.JSONDecodeError as e:
        raise SystemExit(f"{path} 不是合法的 JSON：{e}") from e
    need = ("node", "kind", "file_code", "tab", "scene")
    if not isinstance(nodes, list):
        raise SystemExit(f"{path} 應該是節點陣列")
    bad = [n for n in nodes if not isinstance(n, dict) or any(k not in n for k in need)]
    if bad:
        raise SystemExit(f"{path} 的節點格式不對（每個節點要有 {need}）：{str(bad[:2])[:200]}")
    return nodes


def check_template(path: Path) -> None:
    """Check that the template is a DracuRiot! slot save.

    確認樣板是 DR 的欄位存檔。

    The template must be a JPEG with an embedded PackinOne pack whose ``core``
    has ``scenePlayer``; checked here so a bad template fails at extraction
    instead of when a user downloads a save.

    樣板必須是嵌有 PackinOne 封包、``core`` 有 ``scenePlayer`` 的 JPEG；在這裡檢查，壞樣板才會在擷取時
    失敗，而不是使用者下載存檔時才失敗。

    Args:
        path: the template file
            樣板檔

    Raises:
        SystemExit: if the file is missing or malformed
            若檔案不在或格式不對
    """
    if not path.is_file():
        raise SystemExit(f"存檔樣板不存在：{path}")
    data = path.read_bytes()
    if data[:2] != b"\xff\xd8":
        raise SystemExit(f"存檔樣板不是 JPEG：{path}")
    try:
        root, _ = packinone.load(data)
    except packinone.PackError as e:
        raise SystemExit(f"存檔樣板沒有可讀的 PackinOne 存檔：{path}（{e}）") from e
    core = root.get("core") if isinstance(root, dict) else None
    if not isinstance(core, dict) or not isinstance(core.get("scenePlayer"), dict):
        raise SystemExit(f"存檔樣板缺少 core.scenePlayer：{path}")


def file_tabs(nodes: list[dict]) -> dict[str, str]:
    """Map each file code to the tab of its first in-game flowchart node.

    檔案代號 → 它第一個遊戲內流程圖節點的分頁。

    Args:
        nodes: the official nodes
            官方節點

    Returns:
        file code → tab key
        檔案代號 → 分頁鍵
    """
    out: dict[str, str] = {}
    for n in nodes:
        out.setdefault(n["file_code"], n["tab"])
    return out


def rules(nodes: list[dict], titles: dict | None = None) -> GameRules:
    """Return the graph rules of this game.

    回傳這款遊戲的建圖規則。

    Args:
        nodes: the official nodes
            官方節點
        titles: node key → title overrides (the official titles from the first pass)
            節點鍵 → 標題覆寫（第一輪算出的官方標題）

    Returns:
        the rules
        建圖規則
    """
    tabs = file_tabs(nodes)

    def tab_of_file(f: FileRow) -> str:
        tab = tabs.get(f.file_no)
        if tab in TAB_KEYS:
            return tab
        # 沒有節點的檔（route_azu 等路線入口）看代號或檔名前綴
        m = _FILE_PREFIX.match(f.file_no.removeprefix("route_"))
        return m.group(1) if m and m.group(1) in TAB_KEYS else "common"

    return GameRules(prefix="dr", main_tab="common", tabs=TABS, tab_of_file=tab_of_file,
                     is_after_file=lambda f: f.file_no in AFTER_FILES, parse_chapter=parse_chapter,
                     extra_links=EXTRA_LINKS, titles=titles or {}, default_branch_label="その他")


def parse_chapter(label: str) -> tuple[str, str] | None:
    """Parse a chapter label into ``(chapter, chapter label)``.

    把章節標籤解析成 ``(章節, 章節標籤)``。

    Args:
        label: the line's ``chapter_label``, for example ``CHAPTER 5-2`` or ``AFTER STORY``
            台詞的 ``chapter_label``，例 ``CHAPTER 5-2``、``AFTER STORY``

    Returns:
        ``("5", "CHAPTER 5")``, ``("after", "AFTER STORY")``, or ``None`` if unrecognized
        ``("5", "CHAPTER 5")``、``("after", "AFTER STORY")``；認不得時為 ``None``
    """
    m = _CHAPTER.search(label)
    if m:
        return m.group(1), f"CHAPTER {m.group(1)}"
    if "AFTER" in label.upper():
        return "after", "AFTER STORY"
    return None


def load_rows(conn) -> tuple[list[FileRow], list[SceneRow], list[LineRow], list[LinkRow], dict[int, str]]:
    """Read this game's files, scenes, lines and links, and each line's flowchart node.

    從語料庫讀出這款遊戲的檔案、場景、台詞、連接，以及每句的流程圖節點。

    Args:
        conn: a ``fluencytides_corpus`` connection with dict rows
            ``fluencytides_corpus`` 的連線（列為字典）

    Returns:
        files, scenes, lines, links, and line id → ``attrs.fc_node``
        檔案、場景、台詞、連接，以及台詞 id → ``attrs.fc_node``
    """
    with conn.cursor() as cur:
        cur.execute("SELECT file_id, file_name, file_no, title_ja_jp, title_zh_hant, file_order "
                    "FROM game_script_files WHERE game_id=%s", (GAME_ID,))
        files = [FileRow(r["file_id"], r["file_name"], r["file_no"], r["title_ja_jp"], r["title_zh_hant"],
                         r["file_order"]) for r in cur.fetchall()]
        cur.execute("SELECT s.scene_id, s.file_id, s.label, s.scene_order FROM game_scenes s "
                    "JOIN game_script_files f ON f.file_id = s.file_id WHERE f.game_id=%s", (GAME_ID,))
        scenes = [SceneRow(r["scene_id"], r["file_id"], r["label"], r["scene_order"]) for r in cur.fetchall()]
        cur.execute("SELECT id, scene_id, story_order, kind, chapter_label, "
                    "JSON_UNQUOTE(JSON_EXTRACT(attrs, '$.fc_node')) AS fc_node FROM game_lines "
                    "WHERE game_id=%s AND status='active'", (GAME_ID,))
        lines, fc_of = [], {}
        for r in cur.fetchall():
            lines.append(LineRow(int(r["id"]), r["scene_id"], r["story_order"], r["kind"], r["chapter_label"]))
            if r["fc_node"]:
                fc_of[int(r["id"])] = r["fc_node"]
        cur.execute("SELECT * FROM game_scene_links WHERE game_id=%s ORDER BY link_id", (GAME_ID,))
        links = [LinkRow(
            from_scene_id=r["from_scene_id"], to_scene_id=r["to_scene_id"], kind=r["kind"],
            option_index=r["option_index"], option_text_ja=r["option_text_ja_jp"],
            option_text_zh=r["option_text_zh_hant"], condition_text_ja=r["condition_text_ja_jp"],
            condition_text_zh=r["condition_text_zh_hant"],
            condition_vars=_json(r["condition_vars"], r["link_id"]), effects=_json(r["effects"], r["link_id"]),
            evidence=r["evidence"], note=r["note"], link_id=r["link_id"]) for r in cur.fetchall()]
    return files, scenes, lines, links, fc_of


def _json(raw, link_id: int | None = None):
    if raw is None or isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"game_scene_links {link_id} 的 JSON 欄位格式不對：{e}") from e


def official_titles(result: BuildResult, fc_of: dict[int, str], scene_of: dict[int, str],
                    nodes: list[dict]) -> dict[str, dict]:
    """Map scene nodes to their in-game flowchart titles.

    場景節點 → 遊戲內流程圖的標題。

    A scene node takes the official node of its first member line (in story
    order) that has one: the line's ``fc_node``, or else the node whose
    ``scene`` is the line's ``<file>*<label>``.

    場景節點取成員中第一句（劇情順序）對得到官方節點的台詞：那句的 ``fc_node``，沒有時用 ``scene``
    等於那句 ``<檔名>*<標籤>`` 的節點。

    A file's first node with no match (``★プロローグa`` has only ``dummy1`` lines while its
    official node is ``prologue_A``) takes the file's first official scene node.

    對不到的檔案第一個節點（``★プロローグa`` 的台詞都在 ``dummy1``，官方節點卻是 ``prologue_A``）
    取該檔案的第一個官方場景節點。

    Args:
        result: the first-pass build
            第一輪的建圖結果
        fc_of: line id → ``fc_node``
            台詞 id → ``fc_node``
        scene_of: line id → ``<file>*<label>``
            台詞 id → ``<檔名>*<標籤>``
        nodes: the official nodes
            官方節點

    Returns:
        node key → ``{"ja-JP": …, "zh-Hant": …}``
        節點鍵 → ``{"ja-JP": …, "zh-Hant": …}``
    """
    by_node = {n["node"]: n for n in nodes}
    by_scene: dict[str, dict] = {}
    file_first: dict[str, dict] = {}
    for n in nodes:
        by_scene.setdefault(n["scene"], n)
        if n["kind"] == "scene":
            file_first.setdefault(n["scene"].split("*", 1)[0], n)
    members: dict[str, list[tuple[int, int]]] = {}
    for row in result.rows:
        members.setdefault(row.node_key, []).append((row.seq, row.line_id))
    out = {}
    for node in result.graph.nodes:
        if node.type != "scene" or node.key not in members:
            continue
        n = next((m for _, line_id in sorted(members[node.key])
                  if (m := by_node.get(fc_of.get(line_id, "")) or by_scene.get(scene_of.get(line_id, "")))), None)
        if n is None:
            first = file_first.get(scene_of.get(min(members[node.key])[1], "").split("*", 1)[0])
            if first and node.key == f"dr:{first['file_code']}":
                n = first
        if n and (n.get("title_jp") or n.get("title_tw")):
            out[node.key] = {k: v for k, v in (("ja-JP", n.get("title_jp")), ("zh-Hant", n.get("title_tw"))) if v}
    return out


def coverage_warnings(files: list[FileRow], fc_of: dict[int, str], nodes: list[dict]) -> list[str]:
    """List the gaps between the corpus and the official nodes (written to warnings.txt).

    列出語料庫與官方節點對不上的地方（寫進 warnings.txt，不中止）。

    Args:
        files: the script files
            腳本檔
        fc_of: line id → ``fc_node``
            台詞 id → ``fc_node``
        nodes: the official nodes
            官方節點

    Returns:
        the warnings
        警告

    Raises:
        SystemExit: if an official node names a tab that is not in ``TABS``
            (its route would silently fall into the common tab)
            官方節點的分頁不在 ``TABS`` 裡（該路線會無聲併進共通分頁）
    """
    bad_tabs = sorted({(n["file_code"], n["tab"]) for n in nodes if n["tab"] not in TAB_KEYS})
    if bad_tabs:
        raise SystemExit(f"❌ 官方節點的分頁不在 TABS（{sorted(TAB_KEYS)}）：{bad_tabs}")
    codes = {n["file_code"] for n in nodes}
    tab_of_file = rules(nodes).tab_of_file
    out = [f"檔案 {f.file_name}（{f.file_no}）沒有官方節點，依檔名前綴歸到 {tab_of_file(f)}"
           for f in files if f.file_no not in codes]
    known = {n["node"] for n in nodes}
    missing = sorted({k for k in fc_of.values() if k not in known})
    if missing:
        out.append(f"{len(missing)} 個 fc_node 不在官方節點表（例 {missing[:5]}），這些節點用場景標籤找標題")
    return out


def extract(conn, out_dir: Path, material: Path, template: Path | None, thumbs: Path | None,
            note: str | None = None, voices: Path | None = None, bgm: Path | None = None,
            bgm_audio: bool = False) -> dict:
    """Extract and write the build package.

    擷取並寫出建置包。

    Args:
        conn: a ``fluencytides_corpus`` connection
            ``fluencytides_corpus`` 的連線
        out_dir: the package folder
            建置包資料夾
        material: the asset folder (for the official nodes)
            素材資料夾（讀官方節點）
        template: the save template; ``None`` disables saves
            存檔樣板；``None`` 時不提供存檔
        thumbs: the thumbnail folder, uploaded on import
            縮圖資料夾，匯入時上傳
        note: the note of this version
            這個版本的備註
        voices: the voice folder
            語音資料夾
        bgm: the BGM folder
            BGM 資料夾
        bgm_audio: whether to turn on BGM playback in the config
            是否在設定打開 BGM 播放

    Returns:
        ``source_hash``, ``stats`` and ``warnings``
        ``source_hash``、``stats``、``warnings``
    """
    files, scenes, lines, links, fc_of = load_rows(conn)
    nodes = load_official_nodes(material)
    file_name = {f.file_id: f.file_name for f in files}
    scene_name = {s.scene_id: f"{file_name[s.file_id]}*{s.label}" for s in scenes}
    scene_of = {x.id: scene_name[x.scene_id] for x in lines}
    first = build_story_graph(files, scenes, lines, links, rules(nodes))
    result = build_story_graph(files, scenes, lines, links,
                               rules(nodes, official_titles(first, fc_of, scene_of, nodes)))
    # after story 的入口全靠補充連接；對不到場景時分頁會變孤島，不能只留一行警告
    unresolved = [w for w in result.warnings if w.startswith("補充連接")]
    if unresolved:
        raise SystemExit("❌ after story 的解鎖連接對不到場景（檢查 AFTER_STORIES 的檔案代號與標籤）：\n"
                         + "\n".join(unresolved))
    warnings = coverage_warnings(files, fc_of, nodes) + result.warnings
    config = json.loads(json.dumps(CONFIG))
    if bgm_audio:
        config["bgm_audio"] = True
    if template is None:
        config.pop("saves")
    get_story_game(GAME_ID).parse_config(config)  # 和匯入、API 用同一個設定模型
    manifest = BuildManifest(game_id=GAME_ID, extractor=EXTRACTOR, config=config, stats=result.stats,
                             assets={"thumbs_dir": str(thumbs) if thumbs else None,
                                     "voices_dir": str(voices) if voices else None,
                                     "bgm_dir": str(bgm) if bgm else None},
                             note=note)
    source_hash = write_package(out_dir, manifest, result.graph, result.rows,
                                templates={TEMPLATE_KEY: template} if template else None,
                                mermaid=to_mermaid(result.graph))
    (out_dir / "warnings.txt").write_text("\n".join(warnings) + "\n", encoding="utf-8")
    return {"source_hash": source_hash, "stats": result.stats, "warnings": warnings}


def main() -> None:
    """Run the extractor from the command line.

    命令列進入點。
    """
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="ドラクリオット！：從語料庫產生劇情流程圖建置包")
    parser.add_argument("--out", required=True, type=Path, help="建置包輸出資料夾")
    parser.add_argument("--material", type=Path, default=DEFAULT_MATERIAL,
                        help="素材資料夾（讀 calib/DR_flowchart_nodes.json 的官方標題與分頁）")
    parser.add_argument("--template", type=Path, help="快速存檔樣板（templates/quick.jpg）；省略時不提供存檔")
    parser.add_argument("--thumbs", type=Path, help="縮圖資料夾（<雜湊>.jpg），匯入時上傳")
    parser.add_argument("--voices", type=Path, help="語音資料夾（<voice_file>.mp3），匯入時只上傳台詞用到的檔案")
    parser.add_argument("--bgm", type=Path, help="BGM 資料夾（<code>.ogg），匯入時只上傳 game_bgm_tracks 有的代號")
    parser.add_argument("--enable-bgm-audio", action="store_true",
                        help="在設定打開 BGM 播放（capabilities.bgm）；會改變 source_hash，須正常匯入成新版本")
    parser.add_argument("--note", help="這個版本的備註")
    args = parser.parse_args()
    for p, what in ((args.voices, "語音"), (args.bgm, "BGM"), (args.thumbs, "縮圖")):
        if p and not p.is_dir():
            raise SystemExit(f"{what}資料夾不存在：{p}")
    if args.template:
        check_template(args.template)
    load_official_nodes(args.material)  # 連資料庫之前先確認素材讀得到
    conn = corpus_db.connect()
    try:
        summary = extract(conn, args.out, args.material, args.template, args.thumbs, args.note, voices=args.voices,
                          bgm=args.bgm, bgm_audio=args.enable_bgm_audio)
    finally:
        conn.close()
    stats = summary["stats"]
    print(f"已寫出 {args.out}：{stats['nodes']} 個節點、{stats['edges']} 條邊、{stats['lines']} 句")
    print(f"source_hash = {summary['source_hash']}")
    for tab, s in stats["tabs"].items():
        print(f"  {tab}: {s['nodes']} 節點 / {s['lines']} 句")
    print(f"類型：{stats['types']}")
    if summary["warnings"]:
        print(f"警告 {len(summary['warnings'])} 則（見 warnings.txt）：")
        for w in summary["warnings"][:40]:
            print("  - " + w)


if __name__ == "__main__":
    main()
