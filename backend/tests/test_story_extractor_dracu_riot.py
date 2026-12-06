"""ドラクリオット！流程圖擷取器與適配器的測試（不連資料庫）。

Tests for the DracuRiot! extractor's game rules and its adapter, without a
database: tabs, after stories, chapter parsing, official titles, coverage
warnings, template checks, the shipped config, and saves without variables.
"""

import json
from types import SimpleNamespace

import pytest

from app.infrastructure.krkr import packinone
from app.services.story.registry import get_story_game
from scripts.story.common.scene_graph import FileRow
from scripts.story.extractors import dracu_riot as extractor
from tests.test_story_packinone import _header, _jpeg

NODES = [
    {"node": "pro01*prologue_A", "file_code": "pro01", "kind": "scene", "tab": "common",
     "scene": "★プロローグa（始まり）.ks*prologue_A", "title_jp": "CHAPTER 1-1", "title_tw": "CHAPTER 1-1"},
    {"node": "com14m*Main_part_14miu", "file_code": "com14m", "kind": "option", "tab": "common",
     "scene": "★本編－その１４（美羽アンダーカバー）.ks*Main_part_14miu", "title_jp": "美羽", "title_tw": "美羽"},
    {"node": "eri00*Eri_part_00", "file_code": "eri00", "kind": "option", "tab": "common",
     "scene": "エリナ－その０．５（秘密）.ks*Eri_part_00", "title_jp": "エリナ", "title_tw": "艾莉娜"},
    {"node": "miu04*miu04_02in", "file_code": "miu04", "kind": "scene", "tab": "miu",
     "scene": "x_美羽－その４（初体験）.ks*miu04_02in", "title_jp": "中に出す", "title_tw": None},
    {"node": "nic01*nic_part_01", "file_code": "nic01", "kind": "scene", "tab": "nic",
     "scene": "x_ニコラ－その１（事実）.ks*nic_part_01", "title_jp": "CHAPTER 5-1", "title_tw": "CHAPTER 5-1"},
]


def _file(no: str) -> FileRow:
    return FileRow(1, f"{no}.ks", no, "x", None, 1)


@pytest.mark.parametrize("no, tab", [("pro01", "common"), ("com14m", "common"), ("eri00", "common"),
                                     ("miu04", "miu"), ("nic01", "nic"), ("rio03", "rio"), ("azu04b", "azu"),
                                     ("route_eri", "eri"), ("unknown", "common")])
def test_tab_of_file_follows_the_official_nodes_then_the_prefix(no, tab):
    assert extractor.rules(NODES).tab_of_file(_file(no)) == tab


def test_after_stories_start_from_the_clearing_scene():
    rules = extractor.rules(NODES)
    assert [no for no in ("miu10", "miu11", "rio11", "eri10", "nic06", "azu09", "azu08") if rules.is_after_file(_file(no))] \
        == ["miu11", "rio11", "eri10", "nic06", "azu09"]
    assert {(x.src, x.dst[0]) for x in extractor.EXTRA_LINKS} == {
        (("miu10", "miu10_01com"), "miu11"), (("rio10", "chapter9-1"), "rio11"), (("eri09", "chapter9-2"), "eri10"),
        (("nic05", "chapter8-1"), "nic06"), (("azu08", "chapter9-4"), "azu09")}
    assert all(x.kind == "unlock" and x.evidence == "observed" for x in extractor.EXTRA_LINKS)


@pytest.mark.parametrize("label, expected", [
    ("CHAPTER 1-1", ("1", "CHAPTER 1")),
    ("CHAPTER 9-4", ("9", "CHAPTER 9")),
    ("AFTER STORY", ("after", "AFTER STORY")),
    ("その他", None),
])
def test_parse_chapter(label, expected):
    assert extractor.parse_chapter(label) == expected


def _result(rows, nodes):
    return SimpleNamespace(rows=[SimpleNamespace(node_key=k, seq=s, line_id=i) for k, s, i in rows],
                           graph=SimpleNamespace(nodes=[SimpleNamespace(key=k, type=t) for k, t in nodes]))


def test_official_titles_use_fc_node_then_scene_then_the_files_first_node():
    result = _result(
        rows=[("dr:pro01", 0, 1), ("dr:com14m", 0, 2), ("dr:com14m", 1, 3), ("dr:miu04_02", 0, 4),
              ("dr:miu04_02B", 0, 5), ("dr:nic01_x", 0, 6)],
        nodes=[("dr:pro01", "scene"), ("dr:com14m", "scene"), ("dr:miu04_02", "scene"), ("dr:miu04_02B", "scene"),
               ("dr:nic01_x", "scene")])
    fc_of = {3: "com14m*Main_part_14miu", 4: "miu04*miu04_02in"}
    scene_of = {1: "★プロローグa（始まり）.ks*dummy1", 2: "★本編－その１４（美羽アンダーカバー）.ks*dummy1",
                3: "★本編－その１４（美羽アンダーカバー）.ks*Main_part_14miu", 4: "x_美羽－その４（初体験）.ks*miu04_02",
                5: "x_美羽－その４（初体験）.ks*miu04_02B", 6: "x_ニコラ－その１（事実）.ks*dummy9"}
    assert extractor.official_titles(result, fc_of, scene_of, NODES) == {
        "dr:pro01": {"ja-JP": "CHAPTER 1-1", "zh-Hant": "CHAPTER 1-1"},  # 檔案第一個節點
        "dr:com14m": {"ja-JP": "美羽", "zh-Hant": "美羽"},  # 第一句對不到，第二句的 fc_node
        "dr:miu04_02": {"ja-JP": "中に出す"},  # 只有日文標題
    }  # miu04_02B（劇本變體）與 nic01_x（不是檔案第一個節點）沒有官方標題


def test_coverage_warnings():
    files = [_file("pro01"), FileRow(2, "route_eri.ks", "route_eri", "route_eri", None, 2)]
    warnings = extractor.coverage_warnings(files, {1: "pro01*prologue_A", 2: "xxx*nope"}, NODES)
    assert len(warnings) == 2
    assert "route_eri.ks" in warnings[0] and "xxx*nope" in warnings[1]


def test_shipped_config_validates():
    config = get_story_game("DracuRiot").parse_config(extractor.CONFIG)
    assert config.default_theme == "dracu-night" and config.route_presets == {}
    assert {s.filename for s in config.saves.slots} == {"data_quick_01.jpg", "data_continue.jpg"}


def test_load_official_nodes_reports_bad_files(tmp_path):
    with pytest.raises(SystemExit, match="不存在"):
        extractor.load_official_nodes(tmp_path)
    (tmp_path / "calib").mkdir()
    path = tmp_path / "calib" / "DR_flowchart_nodes.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(SystemExit, match="不是合法的 JSON"):
        extractor.load_official_nodes(tmp_path)
    path.write_text(json.dumps([{"node": "pro01*a"}]), encoding="utf-8")
    with pytest.raises(SystemExit, match="格式不對"):
        extractor.load_official_nodes(tmp_path)
    path.write_text(json.dumps(NODES), encoding="utf-8")
    assert extractor.load_official_nodes(tmp_path) == NODES


def test_check_template(tmp_path):
    with pytest.raises(SystemExit, match="不存在"):
        extractor.check_template(tmp_path / "none.jpg")
    bmp = tmp_path / "quick.bmp"
    bmp.write_bytes(b"BM....")
    with pytest.raises(SystemExit, match="不是 JPEG"):
        extractor.check_template(bmp)
    plain = tmp_path / "plain.jpg"
    plain.write_bytes(_jpeg())
    with pytest.raises(SystemExit, match="PackinOne"):
        extractor.check_template(plain)
    no_player = tmp_path / "no_player.jpg"
    no_player.write_bytes(packinone.embed_in_jpeg(_jpeg(), packinone.pack_data({"core": {}, "user": {}}, _header())))
    with pytest.raises(SystemExit, match="scenePlayer"):
        extractor.check_template(no_player)
    good = tmp_path / "good.jpg"
    good.write_bytes(packinone.embed_in_jpeg(_jpeg(), packinone.pack_data(
        {"core": {"scenePlayer": {"scene": "a.ks*b", "point": 1}}, "user": {"currentChartPos": "pro01*a"}},
        _header())))
    extractor.check_template(good)


# ---------- 適配器 / adapter ----------


def test_adapter_saves_carry_the_branch_flags_along_the_path():
    # 真實存檔的 f 有 com03*select3 這類分歧旗標（校準 calib_choice_effect_long.jsonl），沿用預設做法
    game = get_story_game("DracuRiot")
    index = SimpleNamespace(path_variables=lambda key: {"com03*select3": 1})
    config = game.parse_config(extractor.CONFIG)
    assert game.save_variables(index, "dr:com04", config, None) == {"com03*select3": 1}


def test_coverage_warnings_refuse_an_unknown_tab():
    nodes = [*NODES, {**NODES[3], "file_code": "miu05", "tab": "erina"}]
    with pytest.raises(SystemExit, match="不在 TABS"):
        extractor.coverage_warnings([_file("miu05")], {}, nodes)


def test_coverage_warnings_name_the_tab_a_file_falls_back_to():
    (warning,) = extractor.coverage_warnings([_file("route_eri")], {}, NODES)
    assert warning.endswith("依檔名前綴歸到 eri")
